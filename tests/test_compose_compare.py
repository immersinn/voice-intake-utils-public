# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runtime checks of the `compare` service (change compare-transcription-models, task 2.5), against the rendered
`docker compose config` (no container starts; a stand-in env file replaces the
real .env). Skipped without Docker Compose."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = ROOT / "deploy/compose.yaml"
DOCKER = shutil.which("docker")
GIT = shutil.which("git")
SECRET_WORDS = re.compile("KEY|PASSWORD|SECRET|TOKEN", re.IGNORECASE)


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


pytestmark = pytest.mark.skipif(not _compose_available(), reason="docker compose is not available")


def render(tmp_path: Path, *, profiles: tuple[str, ...] = (), extra: dict[str, str] | None = None) -> dict[str, Any]:
    """The rendered config as a dict. A stand-in env file keeps the real .env out of it."""
    assert DOCKER is not None
    service_env = tmp_path / "service.env"
    service_env.write_text("POSTGRES_PASSWORD=stand-in\n")
    stack_env = tmp_path / "stack.env"
    lines = {"VI_ENV_FILE": str(service_env), "POSTGRES_PASSWORD": "stand-in", **(extra or {})}
    stack_env.write_text("".join(f"{k}={v}\n" for k, v in lines.items()))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("VI_", "COMPARE_", "HF_", "STT_"))}
    cmd = [DOCKER, "compose", "-f", str(COMPOSE_FILE), "--env-file", str(stack_env)]
    for profile in profiles:
        cmd += ["--profile", profile]
    done = subprocess.run(  # noqa: S603 -- fixed argv, stand-in env file
        [*cmd, "config", "--format", "json"], env=env, capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def mounts(service: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {m["target"]: m for m in service["volumes"]}


def test_no_compare_service_or_image_without_the_profile(tmp_path: Path) -> None:
    config = render(tmp_path)
    assert "compare" not in config["services"]
    assert not any("compare" in str(s.get("image", "")) for s in config["services"].values())
    assert not any("compare.Dockerfile" in str(s.get("build", {})) for s in config["services"].values())


def test_compare_service_exists_with_the_profile(tmp_path: Path) -> None:
    compare = render(tmp_path, profiles=("compare",))["services"]["compare"]
    assert compare["image"] == "vi-compare"
    assert compare["build"]["dockerfile"] == "deploy/compare.Dockerfile"
    assert compare["restart"] == "no"
    assert "ports" not in compare
    assert "depends_on" not in compare


def test_compare_mounts_data_read_only_and_only_comparisons_writable(tmp_path: Path) -> None:
    compare = render(tmp_path, profiles=("compare",))["services"]["compare"]
    by_target = mounts(compare)
    assert by_target["/app/raw-data"].get("read_only") is True
    assert by_target["/app/transcriptions"].get("read_only") is True
    writable_binds = {t for t, m in by_target.items() if m["type"] == "bind" and not m.get("read_only")}
    assert writable_binds == {"/app/comparisons"}
    assert by_target["/app/compare-model-cache"]["type"] == "volume"
    assert by_target["/app/compare-model-cache"]["source"] == "compare-model-cache"
    assert compare["tmpfs"] == ["/tmp"]  # noqa: S108 -- the container's own /tmp


def test_compare_has_no_env_file_no_secrets_and_is_hardened(tmp_path: Path) -> None:
    compare = render(tmp_path, profiles=("compare",))["services"]["compare"]
    assert "env_file" not in compare
    assert not [name for name in compare["environment"] if SECRET_WORDS.search(name)]
    assert compare["cap_drop"] == ["ALL"]
    assert compare["security_opt"] == ["no-new-privileges:true"]
    env = compare["environment"]
    assert env["HF_HUB_OFFLINE"] == "1"
    assert env["COMPARE_THREADS"] == "12"
    assert env["STT_CHUNK_MAX_S"] == "30"
    for writable in ("HF_HOME", "TORCH_HOME", "XDG_CACHE_HOME", "HOME"):
        assert env[writable].startswith(("/app/compare-model-cache", "/tmp"))  # noqa: S108


def test_compare_environment_follows_the_host_variables(tmp_path: Path) -> None:
    extra = {"HF_HUB_OFFLINE": "0", "COMPARE_THREADS": "4", "STT_CHUNK_MAX_S": "20"}
    env = render(tmp_path, profiles=("compare",), extra=extra)["services"]["compare"]["environment"]
    assert (env["HF_HUB_OFFLINE"], env["COMPARE_THREADS"], env["STT_CHUNK_MAX_S"]) == ("0", "4", "20")


def test_compare_paths_follow_the_vi_variables(tmp_path: Path) -> None:
    data, comparisons, cache = tmp_path / "data", tmp_path / "cmp", tmp_path / "cache"
    extra = {
        "VI_DATA_ROOT": str(data),
        "VI_COMPARISONS_ROOT": str(comparisons),
        "VI_COMPARE_CACHE": str(cache),
        "VI_IMAGE_COMPARE": "vi-compare:test",
    }
    compare = render(tmp_path, profiles=("compare",), extra=extra)["services"]["compare"]
    assert compare["image"] == "vi-compare:test"
    sources = {t: Path(m["source"]) for t, m in mounts(compare).items()}
    assert sources == {
        "/app/raw-data": data / "raw-data",
        "/app/transcriptions": data / "transcriptions",
        "/app/comparisons": comparisons,
        "/app/compare-model-cache": cache,
    }
    for source in sources.values():
        assert not source.is_relative_to(ROOT), source


def test_comparisons_root_defaults_under_the_data_root(tmp_path: Path) -> None:
    data = tmp_path / "data"
    compare = render(tmp_path, profiles=("compare",), extra={"VI_DATA_ROOT": str(data)})["services"]["compare"]
    assert Path(mounts(compare)["/app/comparisons"]["source"]) == data / "comparisons"


def test_cli_mounts_comparisons_read_write(tmp_path: Path) -> None:
    cli = render(tmp_path, profiles=("tools",))["services"]["cli"]
    comparisons = mounts(cli)["/app/comparisons"]
    assert comparisons["type"] == "bind"
    assert not comparisons.get("read_only")
    assert Path(comparisons["source"]) == ROOT / "comparisons"


def test_git_ignores_files_in_comparisons() -> None:
    assert GIT is not None
    done = subprocess.run(  # noqa: S603 -- fixed argv
        [GIT, "check-ignore", "-q", "comparisons/some-run/sample.json"], cwd=ROOT, check=False
    )
    assert done.returncode == 0
