# SPDX-License-Identifier: AGPL-3.0-or-later
"""deploy/ci-consistency.py: the cross-file CI checks run by `make workflows` and the `workflows-lint` job."""

import importlib.util
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "deploy" / "ci-consistency.py"
FILES = [
    "Makefile",
    "README.md",
    ".node-version",
    ".python-version",
    ".pre-commit-config.yaml",
    ".devcontainer/Dockerfile",
    ".github/workflows/ci.yml",
    ".github/workflows/security.yml",
    ".github/workflows/stt-real.yml",
    ".github/workflows/llm-live.yml",
    ".github/workflows/publish-public.yml",
    "deploy/publish/approved/publish-public.yml",
    "deploy/publish/approved/security-secrets.yml",
    "deploy/github/protect-main.sh",
    "deploy/py.Dockerfile",
    "deploy/compare.Dockerfile",
    "deploy/ui.Dockerfile",
]


def load_module():
    spec = importlib.util.spec_from_file_location("ci_consistency", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A copy of the files the script reads, so a test can break one of them."""
    for rel in FILES:
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, dest)
    return tmp_path


def run(module, root: Path) -> list[str]:
    problems, _ = module.check_versions(root)
    return (
        problems
        + module.check_required_checks(root)
        + module.check_manual_workflows(root)
        + module.check_publish_workflow(root)
        + module.check_os_refresh(root)
        + module.check_worker_image(root)
        + module.check_tracked_env(root)
    )


def sub(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert text.count(old) == 1, old
    path.write_text(text.replace(old, new))


def test_repository_is_consistent():
    assert run(load_module(), REPO) == []


def test_version_mismatch_is_reported(tree: Path):
    sub(tree / "Makefile", "GITLEAKS_VERSION := 8.30.1", "GITLEAKS_VERSION := 8.30.0")
    problems = run(load_module(), tree)
    assert len(problems) == 1
    assert problems[0].startswith("gitleaks: versions disagree:") and "Makefile=8.30.0" in problems[0]


def test_job_missing_from_contexts_and_readme(tree: Path):
    sub(tree / "deploy/github/protect-main.sh", '      "ui-build",\n', "")
    # the README may list the checks elsewhere too (a workflow table): edit the sentence only
    readme = tree / "README.md"
    sentence = "status checks must pass before merge:"
    readme.write_text(
        "".join(
            line.replace("`ui-build`, ", "") if sentence in line else line
            for line in readme.read_text().splitlines(keepends=True)
        )
    )
    assert run(load_module(), tree) == [
        "required checks: job 'ui-build' is not in protect-main.sh contexts",
        "required checks: job 'ui-build' is not in the README required-check sentence",
    ]


def test_schedule_only_job_is_excluded_but_negation_is_not(tree: Path):
    ci = tree / ".github/workflows/ci.yml"
    ci.write_text(
        ci.read_text()
        + "  weekly:\n    if: github.event_name == 'schedule'\n    runs-on: ubuntu-latest\n    steps: []\n"
        + "  not-weekly:\n    if: github.event_name != 'schedule'\n    runs-on: ubuntu-latest\n    steps: []\n"
    )
    problems = run(load_module(), tree)
    assert not any("weekly'" in p and "not-weekly" not in p for p in problems)
    assert "required checks: job 'not-weekly' is not in protect-main.sh contexts" in problems


def test_missing_file_is_a_problem_not_a_traceback(tree: Path):
    (tree / ".devcontainer/Dockerfile").unlink()
    (tree / ".github/workflows/security.yml").unlink()
    problems = run(load_module(), tree)
    assert "gitleaks: no version found in .devcontainer/Dockerfile" in problems
    assert ".github/workflows/security.yml: missing or no `jobs:` section" in problems


def test_jobs_line_with_trailing_comment(tree: Path):
    sub(tree / ".github/workflows/ci.yml", "\njobs:\n", "\njobs:  # all required\n")
    assert run(load_module(), tree) == []


def test_main_exit_codes(tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch):
    module = load_module()
    monkeypatch.setattr("sys.argv", ["ci-consistency.py", "--root", str(tree)])
    assert module.main() == 0
    assert re.match(r"ci-consistency ok: gitleaks [\d.]+; trivy", capsys.readouterr().out)
    sub(tree / ".node-version", "26", "24")
    assert module.main() == 1
    assert "node: versions disagree" in capsys.readouterr().out


@pytest.mark.parametrize("rel", [".github/workflows/stt-real.yml", ".github/workflows/llm-live.yml"])
def test_manual_workflows_must_be_dispatch_only(tree: Path, rel: str):
    module = load_module()
    wf = tree / rel
    sub(wf, "on:\n  workflow_dispatch:\n", "on:\n  push:\n  workflow_dispatch:\n")
    assert [p for p in run(module, tree) if "workflow_dispatch only" in p] == [
        f"{rel}: must trigger on workflow_dispatch only, found ['push', 'workflow_dispatch']"
    ]
    wf.unlink()
    assert f"{rel}: missing" in run(module, tree)


def test_uv_pin_in_py_dockerfile_must_match_devcontainer(tree: Path):
    sub(tree / "deploy/py.Dockerfile", "astral-sh/uv:0.13.8", "astral-sh/uv:0.13.7")
    assert any("uv: versions disagree" in p for p in run(load_module(), tree))


def test_uv_and_python_pins_in_compare_dockerfile_must_match(tree: Path):
    sub(tree / "deploy/compare.Dockerfile", "astral-sh/uv:0.13.8", "astral-sh/uv:0.13.7")
    sub(
        tree / "deploy/compare.Dockerfile",
        "FROM python:3.14-slim-trixie AS builder",
        "FROM python:3.13-slim AS builder",
    )
    problems = run(load_module(), tree)
    assert any("uv: versions disagree" in p for p in problems)
    assert any("python: versions disagree" in p for p in problems)


def test_uv_latest_in_py_dockerfile_is_a_problem(tree: Path):
    sub(tree / "deploy/py.Dockerfile", "astral-sh/uv:0.13.8", "astral-sh/uv:latest")
    assert any("uv: no version found in deploy/py.Dockerfile" in p for p in run(load_module(), tree))


def test_setup_uv_step_without_a_version_is_a_problem(tree: Path):
    sub(tree / ".github/workflows/stt-real.yml", '          version: "0.13.8"', "          # no version")
    problems = run(load_module(), tree)
    assert any("uv: versions disagree" in p and ".github/workflows/stt-real.yml=unpinned" in p for p in problems)


def test_setup_uv_version_must_match_the_dockerfile(tree: Path):
    text = (tree / ".github/workflows/ci.yml").read_text()
    (tree / ".github/workflows/ci.yml").write_text(text.replace('version: "0.13.8"', 'version: "0.13.7"', 1))
    problems = run(load_module(), tree)
    assert any("uv: versions disagree" in p and ".github/workflows/ci.yml=0.13.7" in p for p in problems)


def test_every_setup_uv_step_is_pinned_in_the_repository():
    module = load_module()
    for wf in module.UV_WORKFLOWS:
        versions = module.setup_uv_versions(REPO, wf)
        assert versions, wf
        assert set(versions) == {"0.13.8"}, (wf, versions)


@pytest.mark.parametrize("rel", ["deploy/py.Dockerfile", "deploy/compare.Dockerfile", "deploy/ui.Dockerfile"])
def test_dockerfile_without_os_refresh_is_a_problem(tree: Path, rel: str):
    path = tree / rel
    path.write_text(path.read_text().replace("ARG OS_REFRESH=none\n", ""))
    assert any(rel in p and "OS_REFRESH" in p for p in run(load_module(), tree))


def test_os_refresh_arg_in_the_builder_stage_only_is_a_problem(tree: Path):
    path = tree / "deploy/py.Dockerfile"
    path.write_text(path.read_text().replace("ARG OS_REFRESH=none\n", ""))
    sub(path, "AS builder\n", "AS builder\nARG OS_REFRESH=none\n")
    assert any("deploy/py.Dockerfile" in p and "final stage" in p for p in run(load_module(), tree))


def test_os_refresh_arg_after_the_run_is_a_problem(tree: Path):
    path = tree / "deploy/ui.Dockerfile"
    sub(path, "ARG OS_REFRESH=none\n", "")
    path.write_text(path.read_text() + "ARG OS_REFRESH=none\n")
    assert any("deploy/ui.Dockerfile" in p and "final stage" in p for p in run(load_module(), tree))


def test_build_step_with_name_first_is_still_checked(tree: Path):
    path = tree / ".github/workflows/ci.yml"
    old = (
        "      - uses: docker/build-push-action@v7\n        with:\n          context: .\n"
        "          file: deploy/ui.Dockerfile\n          pull: true\n"
        "          build-args: OS_REFRESH=${{ github.run_id }}-${{ github.run_attempt }}\n"
    )
    new = (
        "      - name: Build ui\n        uses: docker/build-push-action@v7\n        with:\n          context: .\n"
        "          file: deploy/ui.Dockerfile\n"
    )
    sub(path, old, new)
    assert any(".github/workflows/ci.yml" in p and "deploy/ui.Dockerfile" in p for p in run(load_module(), tree))


def test_last_build_step_does_not_borrow_from_the_next_job(tree: Path):
    path = tree / ".github/workflows/ci.yml"
    path.write_text(
        path.read_text()
        + "  later:\n    steps:\n      - uses: docker/build-push-action@v7\n"
        + "        with:\n          file: deploy/x.Dockerfile\n"
    )
    assert any("deploy/x.Dockerfile" in p for p in run(load_module(), tree))


def test_commented_out_settings_do_not_count(tree: Path):
    """Copilot on PR 29: `# pull: true` in a workflow or flags after a `#` in the Makefile are no settings."""
    path = tree / ".github/workflows/ci.yml"
    path.write_text(path.read_text().replace("          pull: true\n", "          # pull: true\n", 1))
    assert any(".github/workflows/ci.yml" in p and "pull: true" in p for p in run(load_module(), tree))
    sub(
        tree / "Makefile",
        "docker build --pull --build-arg OS_REFRESH=$$(date +%s) -f deploy/ui.Dockerfile",
        "docker build -f deploy/ui.Dockerfile # --pull --build-arg OS_REFRESH=$$(date +%s)",
    )
    assert any(p.startswith("Makefile: `docker build`") for p in run(load_module(), tree))


def test_makefile_build_without_pull_is_a_problem(tree: Path):
    sub(
        tree / "Makefile",
        "docker build --pull --build-arg OS_REFRESH=$$(date +%s) -f deploy/ui.Dockerfile",
        "docker build -f deploy/ui.Dockerfile",
    )
    assert any(p.startswith("Makefile: `docker build`") for p in run(load_module(), tree))


def test_a_refresh_without_the_run_attempt_is_a_problem(tree: Path):
    """Copilot on PR 29: a re-run keeps its run_id, so the run_id alone would reuse the cached upgrade layer."""
    path = tree / ".github/workflows/ci.yml"
    path.write_text(path.read_text().replace("-${{ github.run_attempt }}", "", 1))
    assert any(".github/workflows/ci.yml" in p and "OS_REFRESH" in p for p in run(load_module(), tree))


@pytest.mark.parametrize("rel", [".github/workflows/ci.yml", ".github/workflows/security.yml"])
def test_workflow_build_without_os_refresh_is_a_problem(tree: Path, rel: str):
    path = tree / rel
    path.write_text(
        path.read_text().replace(
            "          build-args: OS_REFRESH=${{ github.run_id }}-${{ github.run_attempt }}\n", "", 1
        )
    )
    assert any(rel in p and "OS_REFRESH" in p for p in run(load_module(), tree))


def test_workflow_build_without_pull_is_a_problem(tree: Path):
    path = tree / ".github/workflows/ci.yml"
    path.write_text(path.read_text().replace("          pull: true\n", "", 1))
    assert any("pull: true" in p for p in run(load_module(), tree))


def test_unpinned_semgrep_image_is_a_problem(tree: Path):
    sec = tree / ".github/workflows/security.yml"
    text = sec.read_text()
    sec.write_text(re.sub(r"(image: semgrep/semgrep):[\d.]+", r"\1", text))
    assert any(p.startswith("semgrep: no version found") for p in run(load_module(), tree))


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)  # noqa: S603, S607 -- test fixture repo


def test_tracked_env_file_is_reported(tmp_path: Path):
    module = load_module()
    git(tmp_path, "init", "-q")
    (tmp_path / ".env.example").write_text("A=1\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub/.env.local").write_text("A=1\n")
    git(tmp_path, "add", "-f", ".env.example", "sub/.env.local")
    assert module.check_tracked_env(tmp_path) == [
        "sub/.env.local: a tracked env file (secrets belong in the git-ignored .env; only .env.example is committed)"
    ]
    git(tmp_path, "rm", "-q", "--cached", "sub/.env.local")
    assert module.check_tracked_env(tmp_path) == []


def test_env_file_committed_and_deleted_is_reported(tmp_path: Path):
    module = load_module()
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.invalid")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / ".env").write_text("A=1\n")
    git(tmp_path, "add", "-f", ".env")
    git(tmp_path, "commit", "-q", "-m", "add")
    git(tmp_path, "rm", "-q", ".env")
    git(tmp_path, "commit", "-q", "-m", "remove")
    assert module.check_tracked_env(tmp_path) == [
        ".env: an env file in the git history (rotate what it held and rewrite the history; only .env.example is "
        "committed)"
    ]


def test_env_file_renamed_into_place_and_deleted_is_reported(tmp_path: Path):
    # with rename detection the env file's introduction is an R, not an A: --no-renames makes it an A again
    module = load_module()
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.invalid")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / "settings.txt").write_text("API_KEY=not-a-real-value-but-long-enough\n")
    git(tmp_path, "add", "settings.txt")
    git(tmp_path, "commit", "-q", "-m", "add")
    git(tmp_path, "mv", "settings.txt", ".env.prod")
    git(tmp_path, "commit", "-q", "-m", "rename")
    git(tmp_path, "rm", "-q", ".env.prod")
    git(tmp_path, "commit", "-q", "-m", "remove")
    assert module.check_tracked_env(tmp_path) == [
        ".env.prod: an env file in the git history (rotate what it held and rewrite the history; only .env.example is "
        "committed)"
    ]


def test_tracked_env_check_skips_a_tree_that_is_not_a_repository(tmp_path: Path):
    assert load_module().check_tracked_env(tmp_path) == []


def test_tracked_env_check_reports_a_git_command_that_fails_in_a_work_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    module = load_module()
    git(tmp_path, "init", "-q")
    real_run = subprocess.run

    def failing(cmd: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "ls-files" in cmd:
            return subprocess.CompletedProcess(cmd, 128, "", "fatal: detected dubious ownership")
        return real_run(cmd, *args, **kwargs)  # type: ignore[call-overload]  # noqa: S603

    monkeypatch.setattr(module.subprocess, "run", failing)
    assert module.check_tracked_env(tmp_path) == ["git ls-files failed (exit 128); cannot check for env files"]


def test_tracked_env_check_reports_a_failing_git_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    module = load_module()
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.invalid")
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "x")
    real_run = subprocess.run

    def failing(cmd: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "log" in cmd:
            return subprocess.CompletedProcess(cmd, 128, "", "fatal")
        return real_run(cmd, *args, **kwargs)  # type: ignore[call-overload]  # noqa: S603

    monkeypatch.setattr(module.subprocess, "run", failing)
    assert module.check_tracked_env(tmp_path) == ["git log failed (exit 128); cannot check the history for env files"]


def test_tracked_env_check_reports_a_shallow_repository(tmp_path: Path):
    module = load_module()
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q")
    git(source, "config", "user.email", "t@example.invalid")
    git(source, "config", "user.name", "t")
    for n in ("1", "2"):
        git(source, "commit", "-q", "--allow-empty", "-m", n)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth", "1", source.as_uri(), "clone")
    assert module.check_tracked_env(clone) == [
        "the repository is shallow; the env-file history check needs the full history (fetch-depth: 0)"
    ]


def test_worker_stage_without_os_refresh_is_a_problem(tree: Path):
    path = tree / "deploy/py.Dockerfile"
    text = path.read_text()
    head, tail = text.split("FROM runtime AS worker", 1)
    path.write_text(head + "FROM runtime AS worker" + tail.replace("ARG OS_REFRESH=none\n", "", 1))
    assert any("deploy/py.Dockerfile" in p and "OS_REFRESH" in p for p in run(load_module(), tree))


def test_worker_build_without_its_target_is_a_problem(tree: Path):
    sub(
        tree / ".github/workflows/ci.yml", "          target: worker # the speech model", "          # the speech model"
    )
    assert any("target: worker" in p and "vi-worker:ci" in p for p in run(load_module(), tree))


@pytest.mark.parametrize("image", ["vi-py:ci", "vi-worker:ci"])
def test_both_py_images_must_be_scanned(tree: Path, image: str):
    path = tree / ".github/workflows/security.yml"
    path.write_text(path.read_text().replace(f"image-ref: {image}", "image-ref: vi-ui:ci"))
    assert any(f"does not scan {image}" in p for p in run(load_module(), tree))


@pytest.mark.parametrize("target", ["license-check-image", "trivy-image"])
def test_make_target_that_skips_the_worker_image_is_a_problem(tree: Path, target: str):
    path = tree / "Makefile"
    text = path.read_text()
    start = text.index(f"\n{target}:")
    end = text.index("\n\n", start)
    path.write_text(text[:start] + text[start:end].replace("vi-worker:ci", "vi-ui:ci") + text[end:])
    assert any(f"{target} does not cover vi-worker:ci" in p for p in run(load_module(), tree))


def test_stt_real_must_fetch_with_the_script_and_key_on_the_pins(tree: Path):
    path = tree / ".github/workflows/stt-real.yml"
    text = (
        path.read_text()
        .replace("deploy/fetch-model.py", "other.py")
        .replace("hashFiles('deploy/model-pins.json')", "'x'")
    )
    path.write_text(text)
    problems = run(load_module(), tree)
    assert any("fetch-model.py" in p for p in problems)
    assert any("hash of deploy/model-pins.json" in p for p in problems)


PUBLISH, SECURITY = ".github/workflows/publish-public.yml", ".github/workflows/security.yml"
CHECK = '"$RUNNER_TEMP/snapshot" "$GITHUB_SHA"\n'


@pytest.mark.parametrize(
    ("workflow", "old", "new"),
    [
        (PUBLISH, "  workflow_dispatch:\n", "  pull_request:\n  workflow_dispatch:\n"),
        (PUBLISH, "        default: false\n", "        default: true\n"),
        (PUBLISH, "    environment: public-publish", "    # environment: public-publish"),
        (PUBLISH, 'is no longer the head of main"; exit 1; }', 'is no longer the head of main"; }'),
        (PUBLISH, "\njobs:\n", "\ndefaults:\n  run:\n    shell: sh {0}\njobs:\n"),
        (PUBLISH, "check-snapshot.sh " + CHECK, "check-snapshot.sh " + CHECK.replace("\n", " || true\n")),
        (SECURITY, "check-snapshot.sh " + CHECK, "check-snapshot.sh " + CHECK.replace("\n", " || true\n")),
        (SECURITY, "  secrets:\n", "  secrets:\n    continue-on-error: true\n"),
        (SECURITY, "  secrets:\n", "  other:\n    runs-on: ubuntu-latest\n  secrets:\n"),
        (SECURITY, "\njobs:\n", "\ndefaults:\n  run:\n    shell: sh {0}\njobs:\n"),
        (SECURITY, "    types: [opened, synchronize, reopened, ready_for_review]\n", "    types: [opened]\n"),
    ],
)
def test_an_edit_to_what_publishes_needs_the_approved_copy_too(tree: Path, workflow: str, old: str, new: str):
    sub(tree / workflow, old, new)
    problems = load_module().check_publish_workflow(tree)
    assert problems and all(p.startswith(f"{workflow}: ") for p in problems)


@pytest.mark.parametrize(
    "extra", ["defaults:\n  run:\n    shell: sh {0}\n", "  secrets:\n    if: false\n", '"on": push\n']
)
def test_nothing_after_the_jobs_overrides_the_secrets_job(tree: Path, extra: str):
    path = tree / SECURITY
    path.write_text(path.read_text() + extra)
    assert load_module().check_publish_workflow(tree) == [f"{SECURITY}: only other jobs may follow the `secrets` job"]


@pytest.mark.parametrize("comment", ["# note", "  # note", "\t# note"])
def test_a_comment_does_not_end_the_compared_job(tree: Path, comment: str):
    """The comment and its step after it, copied without the step: the step must still count as part of the job."""
    step = "      - run: 'true'\n"
    path, copy = tree / SECURITY, tree / "deploy/publish/approved/security-secrets.yml"
    sub(path, "\n  semgrep:\n", f"{comment}\n{step}\n  semgrep:\n")
    copy.write_text(copy.read_text() + f"{comment}\n")
    assert any(p.startswith(f"{SECURITY}: differs from") for p in load_module().check_publish_workflow(tree))
    copy.write_text(copy.read_text() + step)
    assert load_module().check_publish_workflow(tree) == []


@pytest.mark.parametrize("missing", [PUBLISH, SECURITY, "deploy/publish/approved/publish-public.yml"])
def test_a_missing_workflow_or_copy_is_reported(tree: Path, missing: str):
    (tree / missing).unlink()
    assert load_module().check_publish_workflow(tree)
