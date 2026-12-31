#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cross-file consistency checks that actionlint cannot do.

Checks that tool versions pinned in several places agree (gitleaks, trivy, actionlint, uv, semgrep, Node, Python),
and that the required status checks in deploy/github/protect-main.sh and in the README's required-check sentence are
exactly the job ids of ci.yml and security.yml (jobs guarded by `github.event_name == 'schedule'` are excluded), and
that stt-real.yml and llm-live.yml are workflow_dispatch only and so not among them, and that publish-public.yml keeps
its triggers and guards. Also that git tracks no `.env` or
`.env.*` except `.env.example`. Stdlib only: the files are parsed with regular expressions; a missing file or an
unparseable workflow is a reported problem, not a traceback.

`make workflows` and the `workflows-lint` CI job run it. Exit 1 with one line per problem, 0 when clean.
Usage: python3 deploy/ci-consistency.py [--root DIR]
"""

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

SCHEDULE_ONLY = re.compile(r"""event_name\s*==\s*['"]schedule['"]""")


def read(root: Path, rel: str) -> str:
    """File contents, or an empty string when the file is missing (callers then report a problem)."""
    path = root / rel
    return path.read_text() if path.is_file() else ""


def find(root: Path, rel: str, pattern: str) -> list[str]:
    """All matches (first group) of a regex in a repo file, in order; empty when the file is missing."""
    return re.findall(pattern, read(root, rel), re.MULTILINE)


UV_WORKFLOWS = (".github/workflows/ci.yml", ".github/workflows/stt-real.yml", ".github/workflows/llm-live.yml")


def setup_uv_versions(root: Path, rel: str) -> list[str]:
    """The `version:` input of every `astral-sh/setup-uv` step in a workflow; `unpinned` for a step without one, which
    would install the latest uv (the action's default) instead of the pinned one."""
    step_re = r"^( *)- uses: astral-sh/setup-uv@\S+[^\n]*\n((?:\1  [^\n]*\n)*)"  # the step and its deeper lines
    steps = re.finditer(step_re, read(root, rel), re.MULTILINE)
    out = []
    for step in steps:
        pin = re.search(r'^\s+version:\s*"?(\d[\w.]*)"?', step.group(2), re.MULTILINE)
        out.append(pin.group(1) if pin else "unpinned")
    return out


def check_versions(root: Path) -> tuple[list[str], list[str]]:
    """Return (problems, summary) for every pinned version that has more than one source."""
    ci, sec = ".github/workflows/ci.yml", ".github/workflows/security.yml"
    dev, mk = ".devcontainer/Dockerfile", "Makefile"
    pins: dict[str, list[tuple[str, list[str]]]] = {
        "gitleaks": [
            (mk, find(root, mk, r"^GITLEAKS_VERSION\s*:?=\s*(\S+)")),
            (sec, find(root, sec, r'GITLEAKS_VERSION:\s*"?([\d.]+)')),
            (PUBLISH_WORKFLOW, find(root, PUBLISH_WORKFLOW, r'GITLEAKS_VERSION:\s*"?([\d.]+)')),
            (dev, find(root, dev, r"^ARG GITLEAKS_VERSION=(\S+)")),
            (
                ".pre-commit-config.yaml",
                find(root, ".pre-commit-config.yaml", r"gitleaks/gitleaks\s+rev:\s*v([\d.]+)"),
            ),
        ],
        "trivy": [
            (mk, find(root, mk, r"^TRIVY_VERSION\s*:?=\s*(\S+)")),
            (sec, find(root, sec, r"^\s+version:\s*v([\d.]+)")),
            (dev, find(root, dev, r"^ARG TRIVY_VERSION=(\S+)")),
        ],
        "actionlint": [
            (mk, find(root, mk, r"^ACTIONLINT_VERSION\s*:?=\s*(\S+)")),
            (ci, find(root, ci, r"docker://rhysd/actionlint:([\w.]+)")),
            (dev, find(root, dev, r"^ARG ACTIONLINT_VERSION=(\S+)")),
        ],
        "uv": [
            (dev, find(root, dev, r"COPY --from=ghcr\.io/astral-sh/uv:([\w.]+)")),
            (
                "deploy/py.Dockerfile",
                find(root, "deploy/py.Dockerfile", r"COPY --from=ghcr\.io/astral-sh/uv:(\d[\w.]*)"),
            ),
            (
                "deploy/compare.Dockerfile",
                find(root, "deploy/compare.Dockerfile", r"COPY --from=ghcr\.io/astral-sh/uv:(\d[\w.]*)"),
            ),
            *[(wf, setup_uv_versions(root, wf)) for wf in UV_WORKFLOWS],
        ],
        "semgrep": [(sec, find(root, sec, r"^\s+image:\s*semgrep/semgrep:(\d[\w.]*)\s*$"))],
        "node": [
            (ci, find(root, ci, r"node-version:\s*\"?(\d+)")),
            (".node-version", find(root, ".node-version", r"^v?(\d+)")),
            ("deploy/ui.Dockerfile", find(root, "deploy/ui.Dockerfile", r"^FROM node:(\d+)")),
        ],
        "python": [
            (ci, find(root, ci, r"^\s*UV_PYTHON:\s*\"?([\d.]+)")),
            (ci, find(root, ci, r"python-version:\s*\"?([\d.]+)")),
            (".python-version", find(root, ".python-version", r"^(\d+\.\d+)")),
            ("deploy/py.Dockerfile", find(root, "deploy/py.Dockerfile", r"^FROM python:(\d+\.\d+)")),
            ("deploy/compare.Dockerfile", find(root, "deploy/compare.Dockerfile", r"^FROM python:(\d+\.\d+)")),
            (dev, find(root, dev, r"^RUN uv python install (\d+\.\d+)")),
        ],
    }
    problems: list[str] = []
    summary: list[str] = []
    for tool, sources in pins.items():
        found = {(path, v) for path, vs in sources for v in vs}
        for path, vs in sources:
            if not vs:
                problems.append(f"{tool}: no version found in {path}")
        values = {v for _, v in found}
        if len(values) > 1:
            detail = ", ".join(f"{path}={v}" for path, v in sorted(found))
            problems.append(f"{tool}: versions disagree: {detail}")
        summary.append(f"{tool} {'/'.join(sorted(values))}")
    return problems, summary


def job_ids(root: Path, rel: str, problems: list[str]) -> set[str]:
    """Job ids of a workflow, excluding jobs whose job-level `if:` restricts them to the schedule event."""
    parts = re.split(r"^jobs:\s*(?:#.*)?$", read(root, rel), maxsplit=1, flags=re.MULTILINE)
    if len(parts) < 2:
        problems.append(f"{rel}: missing or no `jobs:` section")
        return set()
    blocks = re.split(r"^  ([A-Za-z0-9_-]+):\s*(?:#.*)?$", parts[1], flags=re.MULTILINE)
    ids = set()
    for name, body in zip(blocks[1::2], blocks[2::2], strict=True):
        if_line = re.search(r"^    if:\s*(.*)$", body, re.MULTILINE)
        if not (if_line and SCHEDULE_ONLY.search(if_line.group(1))):
            ids.add(name)
    return ids


def compare_checks(where: str, declared: set[str], actual: set[str]) -> list[str]:
    problems = [f"required checks: job '{n}' is not in {where}" for n in sorted(actual - declared)]
    problems += [f"required checks: {where} has '{n}' but no such job exists" for n in sorted(declared - actual)]
    return problems


def check_required_checks(root: Path) -> list[str]:
    problems: list[str] = []
    actual = job_ids(root, ".github/workflows/ci.yml", problems)
    actual |= job_ids(root, ".github/workflows/security.yml", problems)
    contexts = re.search(r'"contexts":\s*\[(.*?)\]', read(root, "deploy/github/protect-main.sh"), re.DOTALL)
    if contexts is None:
        problems.append("deploy/github/protect-main.sh: missing or no `contexts` list")
    else:
        declared = set(re.findall(r'"([^"]+)"', contexts.group(1)))
        problems += compare_checks("protect-main.sh contexts", declared, actual)
    sentence = re.search(r"status checks must pass before merge:([^\n]*)", read(root, "README.md"))
    if sentence is None:
        problems.append("README.md: missing the 'status checks must pass before merge:' sentence")
    else:
        listed = set(re.findall(r"`([^`]+)`", sentence.group(1)))
        problems += compare_checks("the README required-check sentence", listed, actual)
    return problems


MANUAL_WORKFLOWS = (".github/workflows/stt-real.yml", ".github/workflows/llm-live.yml")


def check_manual_workflows(root: Path) -> list[str]:
    """stt-real.yml and llm-live.yml must be workflow_dispatch only, so they never run on push or become required."""
    problems: list[str] = []
    for rel in MANUAL_WORKFLOWS:
        text = read(root, rel)
        if not text:
            problems.append(f"{rel}: missing")
            continue
        on = re.search(r"^on:\s*\n((?:[ \t]+.*\n|[ \t]*\n|[ \t]*#.*\n)*)", text, re.MULTILINE)
        triggers = re.findall(r"^  ([A-Za-z_]+):?", on.group(1), re.MULTILINE) if on else []
        if triggers != ["workflow_dispatch"]:
            problems.append(f"{rel}: must trigger on workflow_dispatch only, found {triggers or 'no `on:` block'}")
    return problems


PUBLISH_WORKFLOW = ".github/workflows/publish-public.yml"


# What decides whether something becomes public, as last approved. Any edit there, even a harmless one, fails until the
# copy is changed with it, so that both show up in the diff (publish-public-snapshot, round 2 Q1).
APPROVED = "deploy/publish/approved"
SECURITY_WORKFLOW = ".github/workflows/security.yml"


def secrets_part(text: str) -> str:
    """security.yml up to the end of its first job, which must be `secrets`: triggers, defaults and the job itself.
    A comment does not end a job, however little it is indented."""
    match = re.match(r"(?:.*\n)*?jobs:\n  secrets:\n(?:(?:    .*|[ \t]*#.*)?\n)*", text)
    return match.group(0).rstrip("\n") + "\n" if match else ""


def check_publish_workflow(root: Path) -> list[str]:
    """publish-public.yml, and the `secrets` job that checks the snapshot on every ready pull request, are exactly the
    approved copies."""
    problems: list[str] = []
    text = read(root, SECURITY_WORKFLOW)
    parts = {
        PUBLISH_WORKFLOW: ("publish-public.yml", read(root, PUBLISH_WORKFLOW)),
        SECURITY_WORKFLOW: ("security-secrets.yml", secrets_part(text)),
    }
    for workflow, (name, found) in parts.items():
        if not found or found != read(root, f"{APPROVED}/{name}"):
            problems.append(f"{workflow}: differs from {APPROVED}/{name}; if the edit is right, make it there too")
    # YAML allows these keys after the jobs as well, where the copy would not show them.
    rest = text[len(parts[SECURITY_WORKFLOW][1]) :].lstrip("\n")
    if (
        (rest and not re.match(r"  [\w-]+:", rest))
        or re.search(r"^[^\s#]", rest, re.MULTILINE)
        or re.search(r"^  [\"']?secrets[\"']?\s*:", rest, re.MULTILINE)
    ):
        problems.append(f"{SECURITY_WORKFLOW}: only other jobs may follow the `secrets` job")
    return problems


IMAGE_DOCKERFILES = ("deploy/py.Dockerfile", "deploy/compare.Dockerfile", "deploy/ui.Dockerfile")
BUILD_WORKFLOWS = (".github/workflows/ci.yml", ".github/workflows/security.yml")


def without_comments(text: str) -> str:
    """The text with `#` comments removed (whole-line and trailing), for YAML and Makefile lines.

    A commented-out `pull: true` or flag is no setting, so the checks must not see it (Copilot on PR 29).
    """
    return "\n".join(re.sub(r"(^|\s)#.*$", "", line) for line in text.splitlines())


def build_steps(text: str) -> list[str]:
    """Text of every workflow step that uses docker/build-push-action, whatever its key order.

    A step is a `- ` list item; it runs until the next line indented no deeper than the item's own dash.
    """
    lines = without_comments(text).splitlines()
    steps: list[str] = []
    for start, line in enumerate(lines):
        item = re.match(r"^(\s*)- ", line)
        if not item:
            continue
        end = start + 1
        while end < len(lines) and (
            not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip()) > len(item[1])
        ):
            end += 1
        block = "\n".join(lines[start:end])
        if re.search(r"^\s*(?:- )?uses:\s*docker/build-push-action", block, re.MULTILINE):
            steps.append(block)
    return steps


# What every CI image build passes: unique per run and per re-run of it.
OS_REFRESH_CI = "OS_REFRESH=${{ github.run_id }}-${{ github.run_attempt }}"


def os_refresh_arg_problem(text: str) -> bool:
    """True unless every image stage (the final one and, in py.Dockerfile, `worker`) declares ARG OS_REFRESH before the
    first RUN that uses ${OS_REFRESH}."""
    stages = re.split(r"^FROM\s", text, flags=re.MULTILINE)[1:]
    images = [stages[-1]] + [st for st in stages[:-1] if re.match(r"\S+ AS worker\b", st)]
    for stage in images:
        arg = re.search(r"^ARG OS_REFRESH=\S+$", stage, re.MULTILINE)
        run = re.search(r"^RUN\b(?:[^\n]*\\\n)*[^\n]*\$\{OS_REFRESH\}", stage, re.MULTILINE)
        if not (arg and run and arg.start() < run.start()):
            return True
    return False


def check_os_refresh(root: Path) -> list[str]:
    """Every image build is fresh (round 5 F5): Dockerfiles take OS_REFRESH; `make images` and CI pass it, pulling."""
    problems: list[str] = []
    for rel in IMAGE_DOCKERFILES:
        text = read(root, rel)
        if not text:
            problems.append(f"{rel}: missing")
        elif os_refresh_arg_problem(text):
            problems.append(
                f"{rel}: the final stage must declare `ARG OS_REFRESH=...` before the RUN that uses `${{OS_REFRESH}}`"
            )
    for line in re.findall(r"^\s*docker build .*$", without_comments(read(root, "Makefile")), re.MULTILINE):
        if "--pull" not in line or "OS_REFRESH=" not in line:
            problems.append(f"Makefile: `docker build` without --pull and --build-arg OS_REFRESH: {line.strip()}")
    for rel in BUILD_WORKFLOWS:
        for step in build_steps(read(root, rel)):
            file = re.search(r"file: (\S+)", step)
            # run_attempt too: a re-run keeps its run_id and would reuse the cached upgrade layer (Copilot on PR 29)
            if "pull: true" not in step or OS_REFRESH_CI not in step:
                problems.append(
                    f"{rel}: build of {file.group(1) if file else '?'} needs `pull: true` and OS_REFRESH in build-args"
                )
    return problems


def check_worker_image(root: Path) -> list[str]:
    """The speech model ships in the `vi-worker` image (target `worker` of py.Dockerfile): CI builds that target under
    that tag, the image scan covers it, and stt-real.yml fetches with deploy/fetch-model.py under a key from
    model-pins.json."""
    problems: list[str] = []
    dockerfile = read(root, "deploy/py.Dockerfile")
    if not re.search(r"^FROM runtime AS worker$", dockerfile, re.MULTILINE):
        problems.append("deploy/py.Dockerfile: no `worker` stage")
    for rel in BUILD_WORKFLOWS:
        for step in build_steps(read(root, rel)):
            if "deploy/py.Dockerfile" not in step:
                continue
            is_worker = "tags: vi-worker:ci" in step
            has_target = re.search(r"^\s*target:\s*worker\s*$", step, re.MULTILINE) is not None
            if is_worker != has_target:
                problems.append(
                    f"{rel}: a py.Dockerfile build must have both `target: worker` and `tags: vi-worker:ci`, or neither"
                )
    sec = without_comments(read(root, ".github/workflows/security.yml"))
    for image in ("vi-py:ci", "vi-worker:ci"):
        if f"image-ref: {image}" not in sec:
            problems.append(f".github/workflows/security.yml: trivy-image does not scan {image}")
    make = without_comments(read(root, "Makefile"))
    for target in ("license-check-image", "trivy-image"):
        body = re.search(rf"^{target}:.*\n((?:\t.*\n)+)", make, re.MULTILINE)
        for image in ("vi-py:ci", "vi-worker:ci"):
            if body is None or image not in body.group(1):
                problems.append(f"Makefile: {target} does not cover {image}")
    real = without_comments(read(root, ".github/workflows/stt-real.yml"))
    if "deploy/fetch-model.py" not in real:
        problems.append(".github/workflows/stt-real.yml: the model is not fetched with deploy/fetch-model.py")
    if "hashFiles('deploy/model-pins.json')" not in real:
        problems.append(".github/workflows/stt-real.yml: the model cache key is not a hash of deploy/model-pins.json")
    return problems


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    """`git -C root <args>`; None when git is unavailable."""
    git = shutil.which("git")
    if git is None:
        return None
    try:
        return subprocess.run(  # noqa: S603 -- fixed argv, no shell
            [git, "-C", str(root), *args], capture_output=True, text=True, check=False
        )
    except OSError:
        return None


def _split_paths(output: str) -> list[str]:
    return [f for f in output.replace("\n", "\0").split("\0") if f]


def _is_env_file(path: str) -> bool:
    return bool(re.fullmatch(r"\.env(\..+)?", path.rsplit("/", 1)[-1])) and not path.endswith(".env.example")


def check_tracked_env(root: Path) -> list[str]:
    """No `.env` or `.env.*` other than `.env.example` may be tracked, now or in any commit reachable from HEAD.

    .gitleaks.toml allowlists those paths (the `dir` scan walks git-ignored files), so the history scan would not flag a
    force-added `.env`, nor one committed and deleted again; this check does (CI checks out the full history for it).
    Skipped when `root` is not a git work tree or git is unavailable; the history part when there is no commit yet.
    A git command that fails in a work tree, or a shallow clone, is a problem: a silent pass would hide a secret.
    """
    inside = _git(root, "rev-parse", "--is-inside-work-tree")
    if inside is None or (inside.returncode != 0 and "not a git repository" in inside.stderr):
        return []
    if inside.returncode != 0:
        return [f"git rev-parse --is-inside-work-tree failed (exit {inside.returncode}); cannot check for env files"]
    if inside.stdout.strip() != "true":
        return []
    shallow = _git(root, "rev-parse", "--is-shallow-repository")
    if shallow is not None and shallow.stdout.strip() == "true":
        return ["the repository is shallow; the env-file history check needs the full history (fetch-depth: 0)"]
    listed = _git(root, "ls-files", "-z")
    if listed is None or listed.returncode != 0:
        return [f"git ls-files failed (exit {listed.returncode if listed else 'none'}); cannot check for env files"]
    tracked = _split_paths(listed.stdout)
    added: list[str] = []
    head = _git(root, "rev-parse", "--verify", "-q", "HEAD")
    if head is not None and head.returncode == 0:
        log = _git(root, "log", "--format=", "--name-only", "-z", "--no-renames", "--diff-filter=A", "HEAD")
        if log is None or log.returncode != 0:
            return [
                f"git log failed (exit {log.returncode if log else 'none'}); cannot check the history for env files"
            ]
        added = _split_paths(log.stdout)
    problems = [
        f"{f}: a tracked env file (secrets belong in the git-ignored .env; only .env.example is committed)"
        for f in sorted({f for f in tracked if _is_env_file(f)})
    ]
    problems += [
        f"{f}: an env file in the git history (rotate what it held and rewrite the history; only .env.example is "
        "committed)"
        for f in sorted({f for f in added if _is_env_file(f)} - set(tracked))
    ]
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1], help="repository root")
    root = parser.parse_args().root
    problems, summary = check_versions(root)
    problems += check_required_checks(root)
    problems += check_manual_workflows(root)
    problems += check_publish_workflow(root)
    problems += check_os_refresh(root)
    problems += check_worker_image(root)
    problems += check_tracked_env(root)
    for line in problems:
        print(line)
    if not problems:
        print("ci-consistency ok: " + "; ".join(summary))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
