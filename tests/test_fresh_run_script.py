# SPDX-License-Identifier: AGPL-3.0-or-later
"""Static checks of deploy/fresh-run.sh (task 10.2): it refuses the live project before doing anything, and it only runs
the live suites after checking that the stack's env names its own throwaway project."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).parent.parent / "deploy" / "fresh-run.sh"
BASH = shutil.which("bash")


def _run(**env: str) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    return subprocess.run(  # noqa: S603 -- fixed script path, no user input
        [BASH, str(SCRIPT)], env={**os.environ, **env}, capture_output=True, text=True, timeout=30, check=False
    )


@pytest.mark.parametrize("project", ["voiceintake", "voiceintake_x"])
def test_refuses_the_live_project(project: str) -> None:
    proc = _run(FRESH_PROJECT=project)
    assert proc.returncode == 2
    assert "live stack" in proc.stderr


@pytest.mark.parametrize("project", ["Bad Name", "-x", "a/b"])
def test_refuses_a_bad_project_name(project: str) -> None:
    proc = _run(FRESH_PROJECT=project)
    assert proc.returncode == 2
    assert "must match" in proc.stderr


def test_refuses_a_bad_port_offset() -> None:
    proc = _run(FRESH_PORT_OFFSET="1e4")
    assert proc.returncode == 2
    assert "port offset" in proc.stderr


def test_live_suites_run_only_after_the_project_check() -> None:
    text = SCRIPT.read_text()
    guard = text.index('[ "${VI_LIVE_COMPOSE_PROJECT:-}" = "$PROJECT" ]')
    assert guard < text.index("&& make test-live)") < text.index("&& make e2e)")
    assert text.index('eval "$("${STACK[@]}" env)"') < guard


def test_real_speech_specs_run_last_and_the_counts_cover_four_recordings() -> None:
    text = SCRIPT.read_text()
    assert text.index("&& make e2e)") < text.index('FRESH_STACK="$PROJECT" npm run --silent test:fresh')
    assert 'expect_counts "$out" 4 3 1' in text
    assert "RECORDINGS=4" in text


def test_the_fresh_playwright_config_refuses_without_a_throwaway_project() -> None:
    config = (Path(__file__).parent.parent / "ui" / "playwright.fresh.config.ts").read_text()
    assert "process.env.FRESH_STACK" in config
    assert "assertThrowawayTarget(stack, baseURL" in config  # ui/e2e/throwaway-guard.ts, unit-tested in Vitest
    assert "fresh-results" in config


def test_seed_without_files_names_one_recording() -> None:
    text = (Path(__file__).parent.parent / "deploy" / "throwaway-stack.sh").read_text()
    assert "audio/*.mp3" not in text


def test_the_real_model_is_the_worker_images_and_no_cache_is_prepared() -> None:
    """Task 1.12: the stack builds the worker image, which carries the model; nothing is copied from a live volume."""
    text = SCRIPT.read_text()
    for gone in ("prepare_model_cache", "fetch-model", "model-cache", "VI_LIVE_ALLOW_MODEL_DOWNLOAD", "VI_STT_CACHE"):
        assert gone not in text.replace("no model cache to prepare", ""), gone


def test_the_throwaway_stack_has_no_fetch_model_and_builds_the_worker_image() -> None:
    stack = (REPO / "deploy" / "throwaway-stack.sh").read_text()
    assert "fetch-model" not in stack
    assert "VI_MODEL_CACHE" not in stack
    assert 'echo "VI_IMAGE_WORKER=vi-worker:$PROJECT"' in stack
    assert '"vi-worker:$PROJECT"' in stack.split("cmd_down() {", 1)[1]  # `down` removes it too
    assert BASH is not None
    proc = subprocess.run(  # noqa: S603 -- fixed script path
        [BASH, str(REPO / "deploy" / "throwaway-stack.sh"), "help"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "fetch-model" not in proc.stdout


def test_the_worker_runs_offline_and_the_egress_check_precedes_the_first_transcription() -> None:
    """Task 7.2: the override is on by default, the egress probe fails the run when the request succeeds, and it runs
    before anything is backfilled (so before any transcription)."""
    text = SCRIPT.read_text()
    assert 'VI_STACK_EXTRA_COMPOSE="$ROOT/deploy/compose.offline-worker.yaml"' in text
    probe = text.index("compose exec -T worker python -c")
    assert "https://huggingface.co" in text and "timeout=5" in text
    assert 'fail "the worker reached huggingface.co' in text
    assert text.index('"${STACK[@]}" up "${up_args[@]}"') < probe < text.index("cli backfill /app/raw-data")


def test_the_model_version_comes_from_the_pins_and_words_are_counted_without_printing_text() -> None:
    text = SCRIPT.read_text()
    assert '"rev:" + json.loads(Path(sys.argv[1]).read_text())["revision"][:16]' in text
    assert '"$ROOT/deploy/model-pins.json"' in text
    assert 'len(seg["words"]) != n' in text and 'seg["text"].split()' in text
    check = text[text.index("model version and word timings") : text.index("transcript front matter carries")]
    assert "print(seg" not in check and 'print(doc["segments"' not in check
    assert text.index('wait --timeout 900 --min-recordings "$RECORDINGS"') < text.index(
        "model version and word timings"
    )


def _env_lines(project: str, extra: str | None, key: str = "VI_LIVE_COMPOSE_FILES") -> str:
    env = {k: v for k, v in os.environ.items() if k != "VI_STACK_EXTRA_COMPOSE"}
    if extra is not None:
        env["VI_STACK_EXTRA_COMPOSE"] = extra
    result = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        ["/bin/bash", str(ROOT / "deploy/throwaway-stack.sh"), "-p", project, "env"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return "\n".join(line for line in result.stdout.splitlines() if key in line)


def test_the_extra_override_is_kept_for_the_project_and_reaches_the_live_suite():
    # The offline-worker override fresh-run passes at `up` (VI_STACK_EXTRA_COMPOSE) is remembered in the project's state
    # folder, so later commands without the variable (wait, compose, down, env) compose the same files.
    project = f"voiceintake-extratest-{os.getpid()}"
    state = ROOT / ".throwaway" / project
    state.mkdir(parents=True)
    try:
        (state / "stack.env").write_text("")
        assert _env_lines(project, None).endswith("compose.throwaway.yaml'")
        override = str(ROOT / "deploy/compose.offline-worker.yaml")
        assert _env_lines(project, override).endswith(f":{override}'")
        (state / "extra-compose").write_text(override + "\n")
        assert _env_lines(project, None).endswith(f":{override}'")
    finally:
        shutil.rmtree(state, ignore_errors=True)


def test_env_marks_the_stack_as_throwaway_for_the_live_suite_guard():
    # The live suite runs `vi transcribe --pending/--recording/--outdated` only when this marker and a project other
    # than the live one are both set (tests/live/stack.py `is_throwaway`).
    project = f"voiceintake-markertest-{os.getpid()}"
    state = ROOT / ".throwaway" / project
    state.mkdir(parents=True)
    try:
        (state / "stack.env").write_text("")
        lines = _env_lines(project, None, "VI_LIVE_THROWAWAY").splitlines()
        assert lines == ["export VI_LIVE_THROWAWAY=1"]
    finally:
        shutil.rmtree(state, ignore_errors=True)


def test_down_composes_the_extra_override_and_removes_the_projects_networks(tmp_path: Path) -> None:
    # Copilot on PR 52: `down` composed only the base file, so fresh-run's internal `offline` network outlived the
    # project, and the state that remembered the override was deleted with it.
    project = f"voiceintake-downtest-{os.getpid()}"
    state = ROOT / ".throwaway" / project
    state.mkdir(parents=True)
    override = str(ROOT / "deploy/compose.offline-worker.yaml")
    (state / "extra-compose").write_text(override + "\n")
    calls = tmp_path / "calls"
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "docker").write_text(
        f'#!/bin/bash\necho "$*" >> {calls}\n[ "$1 $2" = "network ls" ] && echo net-{project}-offline\nexit 0\n'
    )
    (fake / "docker").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "VI_STACK_EXTRA_COMPOSE"}
    env["PATH"] = f"{fake}:{env['PATH']}"
    try:
        result = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
            ["/bin/bash", str(ROOT / "deploy/throwaway-stack.sh"), "-p", project, "down"],
            capture_output=True,
            text=True,
            env=env,
        )
    finally:
        shutil.rmtree(state, ignore_errors=True)
    assert result.returncode == 0, result.stderr
    lines = calls.read_text().splitlines()
    (down,) = [line for line in lines if line.startswith("compose ") and " down " in f"{line} "]
    assert f"-f {override}" in down and f"-p {project}" in down
    assert f"network ls -q --filter label=com.docker.compose.project={project}" in lines
    assert f"network rm net-{project}-offline" in lines
    assert not state.exists()
