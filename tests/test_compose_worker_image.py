# SPDX-License-Identifier: AGPL-3.0-or-later
"""The speech model ships in the worker image, not in a volume (change adopt-fluid-speech-pro, platform-runtime spec):
checked on the rendered `docker compose config` (no container starts). Skipped without Docker Compose."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.callbacks import CallbackManager
from langsmith import utils as langsmith_utils
from pydantic import SecretStr

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = ROOT / "deploy/compose.yaml"
DOCKER = shutil.which("docker")


def _compose_available() -> bool:
    if DOCKER is None:
        return False
    try:
        probe = subprocess.run(  # noqa: S603 -- fixed argv
            [DOCKER, "compose", "version"], capture_output=True, text=True, timeout=30, check=False
        )
    except OSError, subprocess.TimeoutExpired:
        return False
    return probe.returncode == 0


compose = pytest.mark.skipif(not _compose_available(), reason="docker compose is not available")


def _render(
    tmp_path: Path, extra: dict[str, str] | None = None, service: dict[str, str] | None = None
) -> dict[str, Any]:
    assert DOCKER is not None
    service_env = tmp_path / "service.env"
    values = {"POSTGRES_PASSWORD": "stand-in", **(service or {})}
    service_env.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    stack_env = tmp_path / "stack.env"
    lines = {"VI_ENV_FILE": str(service_env), "POSTGRES_PASSWORD": "stand-in", **(extra or {})}
    stack_env.write_text("".join(f"{k}={v}\n" for k, v in lines.items()))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("VI_", "COMPARE_", "HF_", "STT_"))}
    cmd = [DOCKER, "compose", "-f", str(COMPOSE_FILE), "--env-file", str(stack_env), "--profile", "tools"]
    done = subprocess.run(  # noqa: S603 -- fixed argv, stand-in env file
        [*cmd, "config", "--format", "json"], env=env, capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@compose
def test_no_service_mounts_a_model_cache_and_the_volume_is_gone(tmp_path: Path) -> None:
    config = _render(tmp_path)
    assert "model-cache" not in config.get("volumes", {})
    for name in ("api", "worker", "migrate", "cli"):
        service = config["services"][name]
        targets = [m["target"] for m in service.get("volumes", [])]
        assert "/app/model-cache" not in targets, name
        assert "MODEL_CACHE_DIR" not in service.get("environment", {}), name


@compose
def test_the_worker_alone_builds_the_worker_target(tmp_path: Path) -> None:
    services = _render(tmp_path)["services"]
    assert services["worker"]["build"]["target"] == "worker"
    assert services["worker"]["image"] == "vi-worker"
    for name in ("api", "migrate", "cli"):
        assert "target" not in services[name]["build"], name
        assert services[name]["image"] == "vi-py", name


@compose
def test_the_worker_image_tag_follows_vi_image_worker(tmp_path: Path) -> None:
    services = _render(tmp_path, {"VI_IMAGE_WORKER": "vi-worker:test", "VI_IMAGE_PY": "vi-py:test"})["services"]
    assert services["worker"]["image"] == "vi-worker:test"
    assert services["api"]["image"] == "vi-py:test"


def test_the_dockerfile_puts_the_model_below_the_os_refresh_and_keeps_vi_py_model_free() -> None:
    text = (ROOT / "deploy/py.Dockerfile").read_text()
    stages = re.split(r"^FROM ", text, flags=re.MULTILINE)[1:]
    by_name = {m.group(1): s for s in stages if (m := re.search(r" AS (\S+)", s.splitlines()[0]))}
    worker = by_name["worker"]
    assert worker.index("COPY --from=model") < worker.index("OS_REFRESH")
    assert "/opt/models" not in by_name["vi-py"] and "--from=model" not in by_name["vi-py"]
    assert stages[-1].startswith("runtime AS vi-py")  # the default target stays model-free


def test_the_throwaway_override_mounts_the_fixtures_in_api_worker_and_cli() -> None:
    """The fake engine's identity comes from the fixture file in the api and cli as well as the worker; all three load
    the same generated env file, so they get the same STT_ENGINE, VI_ALLOW_FAKES and FAKE_FIXTURES."""
    text = (ROOT / "deploy/compose.throwaway.yaml").read_text()
    for name in ("api", "worker", "cli"):
        assert re.search(rf"^  {name}:\n    volumes:\n      - .+:/app/fixtures:ro$", text, flags=re.MULTILINE), name


def test_make_images_and_scans_cover_the_worker_image() -> None:
    make = (ROOT / "Makefile").read_text()
    assert "--target worker -t vi-worker:ci" in make
    assert "--image vi-py:ci --image vi-worker:ci" in make and "for img in vi-py:ci vi-worker:ci" in make
    assert "vi-py:ci holds files under /opt/models/" in make
    assert "deploy/model-pins.json" in make  # the revision is read from the pins file, not copied
    assert 'fetch-model.py --pins deploy/model-pins.json --dest "$(VI_STT_CACHE)/fluid-speech-pro"' in make


@compose
def test_the_offline_override_puts_the_worker_on_an_internal_network_only(tmp_path: Path) -> None:
    """Task 7.2: with deploy/compose.offline-worker.yaml the worker's only network is internal; postgres and the
    collector join it, and the api and ui stay on the default network that publishes their ports."""
    assert DOCKER is not None
    service_env = tmp_path / "service.env"
    service_env.write_text("POSTGRES_PASSWORD=stand-in\n")
    stack_env = tmp_path / "stack.env"
    stack_env.write_text(f"VI_ENV_FILE={service_env}\nPOSTGRES_PASSWORD=stand-in\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("VI_", "COMPARE_", "HF_", "STT_"))}
    done = subprocess.run(  # noqa: S603 -- fixed argv, stand-in env file
        [
            DOCKER, "compose", "-f", str(COMPOSE_FILE), "-f", str(ROOT / "deploy/compose.offline-worker.yaml"),
            "--env-file", str(stack_env), "config", "--format", "json",
        ],
        env=env, capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    config = json.loads(done.stdout)
    assert config["networks"]["offline"]["internal"] is True
    assert set(config["services"]["worker"]["networks"]) == {"offline"}
    for name in ("postgres", "otel-collector"):
        assert set(config["services"][name]["networks"]) == {"default", "offline"}, name
    for name in ("api", "ui"):
        assert "offline" not in config["services"][name].get("networks", {}), name


LANGSMITH_SWITCHES = (
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING_V2",
    "LANGSMITH_TRACING",
    "LANGCHAIN_TRACING",
    "LANGCHAIN_HANDLER",
    "LANGSMITH_GATEWAY",
)


@compose
@pytest.mark.parametrize("name", ["api", "cli", "migrate", "worker"])
def test_langsmith_is_off_whatever_the_env_file_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """LangSmith would get prompts with transcript text. With every switch true in `.env`, langchain in the container
    traces nothing, still makes model calls, and sends them to Anthropic itself."""
    env = _render(tmp_path, service=dict.fromkeys(LANGSMITH_SWITCHES, "true"))["services"][name]["environment"]

    def use(values: dict[str, str]) -> None:
        for key in LANGSMITH_SWITCHES:
            monkeypatch.setenv(key, values[key])
        langsmith_utils.get_env_var.cache_clear()  # pyright: ignore[reportFunctionMemberAccess]

    def base_url() -> str | None:
        return ChatAnthropic(
            model_name="claude-haiku-5-5", api_key=SecretStr("x"), timeout=1, stop=None
        ).anthropic_api_url

    monkeypatch.delenv("ANTHROPIC_API_URL", raising=False)
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    try:
        use(env)
        assert langsmith_utils.tracing_is_enabled() is False
        CallbackManager.configure()  # raises while an old switch is on and tracing is off
        assert "langchain" not in (base_url() or "")
        use(dict.fromkeys(LANGSMITH_SWITCHES, "true"))  # the probes can tell the difference
        assert langsmith_utils.tracing_is_enabled() is True
        assert "gateway.smith.langchain.com" in (base_url() or "")
    finally:
        monkeypatch.undo()
        langsmith_utils.get_env_var.cache_clear()  # pyright: ignore[reportFunctionMemberAccess]
