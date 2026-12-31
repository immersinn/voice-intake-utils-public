# SPDX-License-Identifier: AGPL-3.0-or-later
"""deploy/planning-only.py lets CI skip its build and test jobs only when a PR changes planning files alone."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/planning-only.py"


def decide(*paths: str) -> str:
    return subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        [sys.executable, "-I", str(SCRIPT)], input="\n".join(paths) + "\n", capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.mark.parametrize(
    "paths",
    [
        ["openspec/changes/compare-transcription-models/proposal.md"],
        ["openspec/changes/x/specs/transcription/spec.md", "openspec/changes/x/questions/round-4-design.md"],
        ["openspec/changes/x/.openspec.yaml", "openspec/changes/x/design.md"],
        ["openspec/backlog.md"],
        ["questions/round-3-m4-process-retro.md", "openspec/backlog.md"],
        ["questions/retros/round-3-m4-process-retro.md"],
    ],
)
def test_planning_files_alone_skip(paths: list[str]):
    assert decide(*paths) == "true"


@pytest.mark.parametrize(
    "paths",
    [
        [],  # an empty diff runs everything
        ["src/voiceintake/cli.py"],
        ["openspec/changes/x/proposal.md", "src/voiceintake/cli.py"],  # one code file is enough
        ["openspec/changes/x/run.py"],  # a script placed in a change folder
        ["openspec/changes/x/scripts/run.sh"],
        ["openspec/changes/archive/2026-11-22-x/tasks.md"],  # archiving syncs specs: a real change
        ["openspec/specs/transcription/spec.md"],
        ["openspec/config.yaml"],
        ["openspec/WORKFLOW.md"],  # process rules, reviewed like any change
        ["questions/sub/round-1.md"],
        ["questions/retros/x/y.md"],  # nothing deeper than retros/
        ["questions/retros/x.py"],
        ["Questions/round-1.md"],  # another case
        ["OpenSpec/changes/x/proposal.md"],
        ["openspec/changes/proposal.md"],  # no change folder
        ["openspec/changes/x/specs/y/.openspec.yaml"],  # the metadata file only sits directly in the change folder
        [".github/workflows/ci.yml"],
        ["AGENTS.md"],
    ],
)
def test_anything_else_runs_everything(paths: list[str]):
    assert decide(*paths) == "false"


def test_a_file_moved_into_a_change_folder_lists_its_old_path(tmp_path: Path):
    # With --no-renames a move shows both paths, so code moved into a planning folder still runs everything.
    def run(*args: str) -> str:
        return subprocess.run(  # noqa: S603 -- fixed argv, git in a throwaway repository
            ["/usr/bin/git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True
        ).stdout

    run("init", "-q", "-b", "main")
    for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
        run("config", k, v)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.md").write_text("code docs\n")
    run("add", ".")
    run("commit", "-qm", "one")
    (tmp_path / "openspec/changes/x").mkdir(parents=True)
    run("mv", "src/a.md", "openspec/changes/x/a.md")
    run("commit", "-qm", "two")
    paths = run("diff", "--no-renames", "--name-only", "HEAD~1...HEAD").split()
    assert sorted(paths) == ["openspec/changes/x/a.md", "src/a.md"]
    assert decide(*paths) == "false"
