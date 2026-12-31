# SPDX-License-Identifier: AGPL-3.0-or-later
"""pr-copilot.sh: files changed in reply to a Copilot review need no record of their own (round 9 Q2)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_pr_state import COPILOT, Setup, git

BOT = "copilot-pull-request-reviewer[bot]"


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    s = Setup(tmp_path)
    s.quota(True)
    return s


def commit_file(s: Setup, name: str, text: str) -> str:
    (s.work / name).write_text(text)
    git(s.work, "add", name)
    git(s.work, "commit", "-m", f"edit {name}")
    return git(s.work, "rev-parse", "HEAD")


def record(s: Setup, base: str, files: list[str]) -> None:
    """A passing code-review record of `files`, written for the current head and committed."""
    head = git(s.work, "rev-parse", "HEAD")
    folder = s.work / "openspec/reviews"
    folder.mkdir(parents=True, exist_ok=True)
    listed = "\n".join(f"- {f} (+1 -0)" for f in files)
    reviewed = "\n".join(f"- {f}" for f in files)
    (folder / "r.md").write_text(
        f"Kind: code-review\nTarget: feature\nBase: {base}\nHead: {head}\nSince: -\nVerdict: pass\n\n"
        f"## Diff files\n\n{listed}\n\n## Files reviewed\n\n{reviewed}\n\n## Findings\n"
    )
    git(s.work, "add", "-A")
    git(s.work, "commit", "-m", "record")


REVIEW_ID = 101


def copilot_reviewed(s: Setup, commit: str) -> None:
    review = {"id": REVIEW_ID, "user": {"login": BOT}, "submitted_at": "2026-01-01T00:00:00Z", "commit_id": commit}
    (s.state / "reviews.json").write_text(json.dumps([review]))


def threads(s: Setup, *resolved: bool, review_id: int = REVIEW_ID) -> None:
    """Review threads whose first comment belongs to Copilot review `review_id`."""
    nodes = [
        {
            "id": str(i),
            "isResolved": r,
            "comments": {"nodes": [{"author": {"login": "Copilot"}, "pullRequestReview": {"databaseId": review_id}}]},
        }
        for i, r in enumerate(resolved)
    ]
    (s.state / "threads.json").write_text(json.dumps(nodes))


def output(s: Setup) -> str:
    env = {"PATH": f"{s.bin}:{os.environ['PATH']}", "HOME": str(s.bin), "GH_RETRY_DELAYS": "0 0"}
    out = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        ["/bin/bash", str(COPILOT), "7", "--dry-run"],
        cwd=s.work,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    return out.stdout


def cover_line(s: Setup) -> str:
    return next(ln for ln in output(s).splitlines() if "covered by" in ln or "no checked code-review record" in ln)


@pytest.fixture
def after_copilot(setup: Setup) -> Setup:
    """g reviewed by us, then Copilot reviewed that commit, then g was edited in reply."""
    base = git(setup.work, "rev-parse", "HEAD")
    (setup.state / "base").write_text(base)
    commit_file(setup, "g", "one\n")
    record(setup, base, ["g"])
    copilot_reviewed(setup, git(setup.work, "rev-parse", "HEAD"))
    commit_file(setup, "g", "one\ntwo\n")
    return setup


def test_files_changed_since_the_copilot_review_count_as_covered_when_every_thread_is_resolved(after_copilot: Setup):
    threads(after_copilot, True, True)
    line = cover_line(after_copilot)
    assert line.startswith("[ok]") and "taken as covered by the Copilot round" in line and ": g" in line


def test_a_copilot_review_without_threads_exempts_nothing(after_copilot: Setup):
    """Nothing to fix means nothing was changed in reply: later work needs a record of its own."""
    line = cover_line(after_copilot)
    assert line.startswith("[REFUSE] no checked code-review record") and "reviewed: g" in line


def test_threads_from_an_earlier_copilot_review_only_exempt_nothing(after_copilot: Setup):
    threads(after_copilot, True, review_id=REVIEW_ID - 1)
    assert cover_line(after_copilot).startswith("[REFUSE] no checked code-review record")


def test_a_rebase_since_the_copilot_review_exempts_nothing(after_copilot: Setup):
    """The reviewed commit is no longer an ancestor: the diff would also hold the base's changes."""
    threads(after_copilot, True)
    base = (after_copilot.state / "base").read_text()
    git(after_copilot.work, "reset", "--hard", base)
    commit_file(after_copilot, "g", "rebased\n")
    assert cover_line(after_copilot).startswith("[REFUSE] no checked code-review record")


def test_a_merge_of_the_base_since_the_copilot_review_exempts_nothing(after_copilot: Setup):
    """The reviewed commit is still an ancestor, but the merge brings the base's changes into the range."""
    threads(after_copilot, True)
    pr_head = git(after_copilot.work, "rev-parse", "HEAD")
    base = (after_copilot.state / "base").read_text()
    git(after_copilot.work, "checkout", "-q", "--detach", base)
    commit_file(after_copilot, "a", "from the base\n")
    other = git(after_copilot.work, "rev-parse", "HEAD")
    git(after_copilot.work, "checkout", "-q", "-B", "feature", pr_head)
    git(after_copilot.work, "merge", "-q", "--no-edit", other)
    line = cover_line(after_copilot)
    assert line.startswith("[REFUSE] no checked code-review record") and "Copilot round" not in line


def test_covers_refuses_a_copilot_commit_that_is_not_an_ancestor(after_copilot: Setup):
    reviewed = json.loads((after_copilot.state / "reviews.json").read_text())[0]["commit_id"]
    base = (after_copilot.state / "base").read_text()
    git(after_copilot.work, "reset", "--hard", base)
    commit_file(after_copilot, "g", "rebased\n")
    script = Path(__file__).resolve().parents[1] / "deploy/review-record.py"
    out = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        [sys.executable, "-I", str(script), "covers", "--base", base, "--copilot-reviewed", reviewed],
        cwd=after_copilot.work,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert out.returncode == 2 and "not an ancestor" in out.stdout + out.stderr


def test_an_unresolved_thread_keeps_the_rule_as_before(after_copilot: Setup):
    threads(after_copilot, True, False)
    line = cover_line(after_copilot)
    assert line.startswith("[REFUSE] no checked code-review record") and "reviewed: g" in line


def test_no_earlier_copilot_review_keeps_the_rule_as_before(after_copilot: Setup):
    (after_copilot.state / "reviews.json").unlink()
    assert cover_line(after_copilot).startswith("[REFUSE] no checked code-review record")


def test_a_file_unchanged_since_the_copilot_review_and_never_reviewed_is_still_refused(setup: Setup):
    base = git(setup.work, "rev-parse", "HEAD")
    (setup.state / "base").write_text(base)
    commit_file(setup, "h", "never reviewed\n")
    commit_file(setup, "g", "one\n")
    record(setup, base, ["g"])
    copilot_reviewed(setup, git(setup.work, "rev-parse", "HEAD"))
    threads(setup, True)
    commit_file(setup, "g", "one\ntwo\n")
    line = cover_line(setup)
    assert line.startswith("[REFUSE] no checked code-review record")
    assert "reviewed: h;" in line and "taken as covered by the Copilot round" in line


def test_covers_refuses_a_copilot_commit_with_a_merge_since(after_copilot: Setup):
    reviewed = json.loads((after_copilot.state / "reviews.json").read_text())[0]["commit_id"]
    pr_head = git(after_copilot.work, "rev-parse", "HEAD")
    base = (after_copilot.state / "base").read_text()
    git(after_copilot.work, "checkout", "-q", "--detach", base)
    commit_file(after_copilot, "a", "from the base\n")
    other = git(after_copilot.work, "rev-parse", "HEAD")
    git(after_copilot.work, "checkout", "-q", "-B", "feature", pr_head)
    git(after_copilot.work, "merge", "-q", "--no-edit", other)
    script = Path(__file__).resolve().parents[1] / "deploy/review-record.py"
    out = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        [sys.executable, "-I", str(script), "covers", "--base", base, "--copilot-reviewed", reviewed],
        cwd=after_copilot.work,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert out.returncode == 2 and "merge commit" in out.stdout + out.stderr
