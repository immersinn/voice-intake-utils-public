# SPDX-License-Identifier: AGPL-3.0-or-later
"""commit-paths.sh refuses a path without a change and always ends with one result line (retro F2, F3)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/commit-paths.sh"

# fake uv: `uv run pre-commit run ...` fails when "hook-fails" (commit-msg stage: "msg-fails") exists next to it
FAKE_UV = r"""#!/bin/bash
d=$(dirname "$0")
case "$*" in
  *--hook-stage*) [ ! -e "$d/msg-fails" ] || { echo "bad message" >&2; exit 1; } ;;
  *) [ ! -e "$d/hook-fails" ] || { echo "hook failed" >&2; exit 1; } ;;
esac
exit 0
"""


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 -- fixed argv, git in a throwaway repository
        ["/usr/bin/git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


class Setup:
    def __init__(self, tmp_path: Path):
        self.work = tmp_path / "work"
        git(tmp_path, "init", "-b", "main", str(self.work))
        for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            git(self.work, "config", k, v)
        for name in ("a.txt", "b.txt", "gone.txt"):
            (self.work / name).write_text("one\n")
        (self.work / "d").mkdir()
        (self.work / "d/c.txt").write_text("one\n")
        git(self.work, "add", ".")
        git(self.work, "commit", "-m", "init")
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        uv = self.bin / "uv"
        uv.write_text(FAKE_UV)
        uv.chmod(0o755)
        self.script = tmp_path / "commit-paths.sh"
        shutil.copy(SCRIPT, self.script)
        self.msg = tmp_path / "msg.txt"
        self.tmp = tmp_path / "tmpdir"
        self.tmp.mkdir()
        self.msg.write_text("feat(x): y\n")

    def run(self, *paths: str, msg: bool = True) -> subprocess.CompletedProcess[str]:
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.bin), "TMPDIR": str(self.tmp)}
        args = [str(self.msg), *paths] if msg else list(paths)
        # stdout and stderr share one pipe, as in `... 2>&1 | tail -1`
        return subprocess.run(  # noqa: S603 -- fixed argv, a copy of the repository's own script
            ["/bin/bash", str(self.script), *args],
            cwd=self.work,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )

    def head(self) -> str:
        return git(self.work, "rev-parse", "HEAD")


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def last(out: subprocess.CompletedProcess[str]) -> str:
    return out.stdout.rstrip("\n").splitlines()[-1]


def test_success_ends_with_the_committed_line(setup: Setup):
    (setup.work / "a.txt").write_text("two\n")
    (setup.work / "untouched.txt").write_text("other agent\n")
    out = setup.run("a.txt")
    assert out.returncode == 0, out.stdout
    assert last(out) == f"commit-paths: committed {git(setup.work, 'rev-parse', '--short', 'HEAD')}"
    assert "left as they are" in out.stdout
    assert out.stdout.index("left as they are") < out.stdout.index("commit-paths: committed")


def test_hook_failure_ends_with_failed_line_and_commits_nothing(setup: Setup):
    (setup.bin / "hook-fails").write_text("")
    (setup.work / "a.txt").write_text("two\n")
    before = setup.head()
    out = setup.run("a.txt")
    assert out.returncode != 0
    assert last(out) == "commit-paths: FAILED at hooks"
    assert setup.head() == before


def test_commit_msg_failure_names_its_step(setup: Setup):
    (setup.bin / "msg-fails").write_text("")
    (setup.work / "a.txt").write_text("two\n")
    before = setup.head()
    out = setup.run("a.txt")
    assert out.returncode != 0
    assert last(out) == "commit-paths: FAILED at commit-msg"
    assert setup.head() == before


def test_path_without_a_change_refuses_and_names_it(setup: Setup):
    (setup.work / "a.txt").write_text("two\n")
    before = setup.head()
    out = setup.run("a.txt", "b.txt")
    assert out.returncode == 1
    assert "commit-paths: no change in 'b.txt' (a missed edit?)" in out.stdout
    assert "no change in 'a.txt'" not in out.stdout
    assert last(out) == "commit-paths: FAILED at paths"
    assert setup.head() == before


def test_all_unchanged_still_refuses(setup: Setup):
    out = setup.run("a.txt", "b.txt")
    assert out.returncode == 1
    assert "no change in 'a.txt'" in out.stdout
    assert "no change in 'b.txt'" in out.stdout
    assert last(out) == "commit-paths: FAILED at paths"


def test_staged_deletion_is_accepted(setup: Setup):
    git(setup.work, "rm", "-q", "gone.txt")
    (setup.work / "a.txt").write_text("two\n")
    out = setup.run("gone.txt", "a.txt")
    assert out.returncode == 0, out.stdout
    assert last(out).startswith("commit-paths: committed ")
    assert not (setup.work / "gone.txt").exists()


def test_directory_counts_when_something_below_changed(setup: Setup):
    (setup.work / "d/c.txt").write_text("two\n")
    out = setup.run("d")
    assert out.returncode == 0, out.stdout


def test_unknown_path_exits_2_with_failed_line(setup: Setup):
    out = setup.run("nope.txt")
    assert out.returncode == 2
    assert "unknown path 'nope.txt'" in out.stdout
    assert last(out) == "commit-paths: FAILED at paths"


def test_usage_error_exits_2_with_failed_line(setup: Setup):
    out = setup.run("only-one-arg", msg=False)
    assert out.returncode == 2
    assert last(out) == "commit-paths: FAILED at args"


def test_a_refusal_leaves_the_index_as_it_was(setup: Setup):
    # code review of PR 26: the refusal used to come after `git add` of the other paths, leaving them staged
    (setup.work / "a.txt").write_text("two\n")
    out = setup.run("a.txt", "b.txt")
    assert out.returncode == 1
    assert git(setup.work, "diff", "--cached", "--name-only") == ""


def test_an_untracked_new_file_counts_as_a_change(setup: Setup):
    (setup.work / "new.txt").write_text("x\n")
    out = setup.run("new.txt")
    assert out.returncode == 0, out.stdout
    assert last(out).startswith("commit-paths: committed ")


def test_a_staged_edit_restored_in_the_working_copy_is_refused(setup: Setup):
    # Copilot on PR 26: b.txt staged, then its working copy put back to HEAD; `git add -A` would stage HEAD again
    (setup.work / "a.txt").write_text("two\n")
    (setup.work / "b.txt").write_text("two\n")
    git(setup.work, "add", "b.txt")
    (setup.work / "b.txt").write_text("one\n")
    before = setup.head()
    out = setup.run("a.txt", "b.txt")
    assert out.returncode == 1
    assert "commit-paths: no change in 'b.txt' (a missed edit?)" in out.stdout
    assert setup.head() == before


def test_a_staged_deletion_recreated_unchanged_is_refused(setup: Setup):
    # Copilot round 2 on PR 26: b.txt staged for deletion, then recreated with its HEAD content
    (setup.work / "a.txt").write_text("two\n")
    git(setup.work, "rm", "-q", "b.txt")
    (setup.work / "b.txt").write_text("one\n")
    before = setup.head()
    out = setup.run("a.txt", "b.txt")
    assert out.returncode == 1
    assert "commit-paths: no change in 'b.txt' (a missed edit?)" in out.stdout
    assert setup.head() == before


def test_an_unstaged_deletion_counts_as_a_change(setup: Setup):
    (setup.work / "b.txt").unlink()
    out = setup.run("b.txt")
    assert out.returncode == 0, out.stdout
    assert git(setup.work, "ls-files", "b.txt") == ""


def test_the_probe_index_is_removed(setup: Setup):
    (setup.work / "a.txt").write_text("two\n")
    setup.run("a.txt")
    (setup.work / "a.txt").write_text("three\n")
    setup.run("a.txt", "b.txt")  # a refusal too
    assert list(setup.tmp.iterdir()) == []
