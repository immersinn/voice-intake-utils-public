# SPDX-License-Identifier: AGPL-3.0-or-later
"""deploy/review-record.py: review records that prove a review ran (process retro round 6, F5 and Q1)."""

import datetime
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/review-record.py"
FAKE_GH = r"""#!/bin/bash
[ "$1 $2" = "pr view" ] || exit 1
[ "$3" = "5" ] || { echo "no such PR" >&2; exit 1; }
head=$(cat "$(dirname "$0")/pr_head" 2>/dev/null || git rev-parse HEAD)
echo "{\"baseRefName\": \"main\", \"headRefOid\": \"$head\"}"
"""


class Repo:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "repo"
        self.root.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        gh = self.bin / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        self.git("init", "-b", "main")
        for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git("config", k, v)
        self.write("a.py", "1\n")
        self.write("b.py", "1\n")
        self.commit("base")
        self.git("checkout", "-b", "phase/chg/1")
        (self.root / "openspec/changes/chg").mkdir(parents=True)

    def git(self, *args: str) -> str:
        return subprocess.run(  # noqa: S603 -- fixed argv, git in a throwaway repository
            ["/usr/bin/git", *args], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout.strip()

    def write(self, rel: str, text: str) -> None:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def commit(self, msg: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.bin)}
        return subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
            [sys.executable, "-I", str(SCRIPT), *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )

    def covers(self, *args: str) -> subprocess.CompletedProcess[str]:
        return self.run("covers", "--base", "main", *args)

    def new(self, *args: str) -> Path:
        out = self.run("new", *args)
        assert out.returncode == 0, out.stderr
        return self.root / out.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    r = Repo(tmp_path)
    r.write("a.py", "1\n2\n3\n")
    r.write("sub/c.py", "x\n")
    r.commit("work")
    return r


def fill(path: Path, verdict: str = "pass", reviewed: str | None = None, finding: str = "") -> None:
    text = path.read_text()
    text = text.replace("Verdict: pending", f"Verdict: {verdict}")
    if reviewed is None:
        reviewed = "\n".join(f"- {m}" for m in re.findall(r"^- (\S+) \(\+", text, re.M))
    text = text.replace("## Files reviewed\n", f"## Files reviewed\n\n{reviewed}\n", 1)
    text = text.replace("## Findings\n", f"## Findings\n\n{finding}\n", 1)
    path.write_text(text)


def problems(repo: Repo, path: Path) -> list[str]:
    out = repo.run("check", str(path))
    assert out.returncode == 1, out.stdout
    return [ln for ln in out.stdout.splitlines() if ln.startswith("problem: ")]


# new


def test_new_writes_the_facts_for_a_branch_target(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    text = path.read_text()
    head = repo.git("rev-parse", "HEAD")
    assert path.parent == repo.root / "openspec/changes/chg/reviews"
    assert re.fullmatch(r"\d{4}-\d\d-\d\d-code-review-" + head[:7] + r"\.md", path.name)
    assert "Kind: code-review\nTarget: phase/chg/1\n" in text
    assert f"Base: {repo.git('rev-parse', 'main')}\nHead: {head}\nSince: -\n" in text
    assert "Verdict: pending" in text
    assert "- a.py (+2 -0)\n- sub/c.py (+1 -0)" in text
    assert "{{" not in text


def test_a_pr_number_needs_gh_to_answer(repo: Repo):
    repo.git("update-ref", "refs/remotes/origin/main", "main")
    ok = repo.run("new", "code-review", "5", "--dir", "openspec/reviews")
    assert ok.returncode == 0, ok.stderr
    assert "Base: " + repo.git("rev-parse", "main") in (repo.root / ok.stdout.strip()).read_text()
    bad = repo.run("new", "code-review", "6")
    assert bad.returncode == 2
    assert "cannot read PR 6" in bad.stderr


def test_no_base_asks_for_one(repo: Repo):
    out = repo.run("new", "code-review", "phase/chg/1")
    assert out.returncode == 1
    assert out.stderr.startswith("error: no base") and "--base" in out.stderr


def test_unknown_kind_and_git_errors_are_usage_errors(repo: Repo):
    assert repo.run("new", "lint", "phase/chg/1", "--base", "main").returncode == 2
    assert repo.run("new", "code-review", "phase/chg/1", "--base", "nonexistent").returncode == 2


def test_change_folder_comes_from_the_branch_or_the_flag_or_falls_back(repo: Repo):
    assert repo.new("code-review", "phase/chg/1", "--base", "main").parent.name == "reviews"
    assert repo.new("code-review", "phase/chg/1", "--base", "main").parent.parent.name == "chg"
    (repo.root / "openspec/changes/other").mkdir()
    assert repo.new("code-review", "phase/chg/1", "--base", "main", "--change", "other").parent.parent.name == "other"
    repo.git("checkout", "-b", "chore/chg/topic")
    assert repo.new("code-review", "phase/chg/1", "--base", "main").parent.parent.name == "chg"
    repo.git("checkout", "-b", "chore/nochange/topic")
    assert repo.new("code-review", "phase/chg/1", "--base", "main").parent == repo.root / "openspec/reviews"
    repo.git("checkout", "-b", "feature")
    assert repo.new("code-review", "phase/chg/1", "--base", "main").parent == repo.root / "openspec/reviews"
    out = repo.run("new", "code-review", "phase/chg/1", "--base", "main", "--dir", "elsewhere")
    assert (
        out.returncode == 1
        and "records go in openspec/reviews/" in out.stderr
        and "archive/<dated-change>" in out.stderr
    )
    explicit = repo.new("code-review", "phase/chg/1", "--base", "main", "--dir", "openspec/changes/zz/reviews")
    assert explicit.parent == repo.root / "openspec/changes/zz/reviews"


def test_a_taken_name_gets_a_suffix(repo: Repo):
    first = repo.new("code-review", "phase/chg/1", "--base", "main", "--dir", "openspec/reviews")
    second = repo.new("code-review", "phase/chg/1", "--base", "main", "--dir", "openspec/reviews")
    third = repo.new("code-review", "phase/chg/1", "--base", "main", "--dir", "openspec/reviews")
    assert [p.stem[-2:] for p in (second, third)] == ["-2", "-3"]
    assert second.stem.startswith(first.stem)


def test_a_bare_commit_target_is_refused_but_a_hex_branch_name_is_not(repo: Repo):
    head = repo.git("rev-parse", "HEAD")
    # An all-digit prefix reads as a PR number, so abbreviate to the first length with a letter (about 1 in 27 7-char
    # prefixes is all digits).
    short = head[: next(n for n in range(7, 41) if not head[:n].isdigit())]
    for target in (head, short):
        out = repo.run("new", "code-review", target, "--base", "main")
        assert out.returncode == 1
        assert out.stderr.startswith("error: ") and "bare commit" in out.stderr and "PR number" in out.stderr
    repo.git("branch", "abc1234")
    assert repo.run("new", "code-review", "abc1234", "--base", "main").returncode == 0
    # hex that resolves to nothing is nothing at all
    out = repo.run("new", "code-review", "deadbeef", "--base", "main")
    assert out.returncode == 1 and "unknown target" in out.stderr


def test_file_paths_limit_the_diff(repo: Repo):
    text = repo.new("code-review", "a.py", "--base", "main").read_text()
    assert "- a.py (+2 -0)" in text and "c.py" not in text
    assert "Target: a.py" in text
    mixed = repo.run("new", "code-review", "a.py", "phase/chg/1", "--base", "main")
    assert mixed.returncode == 2


def test_since_diffs_from_that_commit_and_binary_files_show_a_dash(repo: Repo):
    mid = repo.git("rev-parse", "HEAD")
    (repo.root / "bin.dat").write_bytes(b"\0\1\2")
    repo.write("b.py", "1\n2\n")
    repo.commit("more")
    text = repo.new("code-review", "phase/chg/1", "--since", mid).read_text()
    assert f"Since: {mid}\n" in text and "Base: -\n" in text
    assert "- b.py (+1 -0)" in text and "- bin.dat (+- --)" in text and "a.py" not in text
    bad = repo.run("new", "code-review", "phase/chg/1", "--since", "nonexistent")
    assert bad.returncode == 2


# check


def test_check_passes_a_filled_record(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path)
    out = repo.run("check", str(path))
    assert out.returncode == 0 and out.stdout == f"ok: {path}\n"
    fill_f = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(fill_f, "findings", finding="- null bug: fixed in abc1234")
    assert repo.run("check", str(fill_f)).returncode == 0


def test_check_refuses_a_fresh_record_as_pending(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    found = problems(repo, path)
    assert any("verdict is pending" in p for p in found)
    assert any("not listed under Files reviewed: a.py, sub/c.py" in p for p in found)


def test_check_refuses_missing_and_empty_files(repo: Repo):
    assert "missing" in problems(repo, repo.root / "nope.md")[0]
    empty = repo.root / "empty.md"
    empty.write_text(" \n")
    assert "empty" in problems(repo, empty)[0]


def test_check_tells_not_run_from_pending_and_rejects_other_verdicts(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path, "not-run")
    assert any("verdict is not-run" in p and "did not happen" in p for p in problems(repo, path))
    path.write_text(path.read_text().replace("Verdict: not-run", "Verdict: maybe"))
    assert any("'maybe' is not pass or findings" in p for p in problems(repo, path))
    path.write_text(path.read_text().replace("Verdict: maybe\n", ""))
    assert any("'' is not pass" in p for p in problems(repo, path))


def test_check_flags_a_left_placeholder(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path)
    path.write_text(path.read_text() + "\n{{kind}}\n")
    assert any("placeholder" in p for p in problems(repo, path))


def test_check_flags_a_hex_target_only_when_it_resolves_to_a_commit_and_is_no_branch(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path)
    short = repo.git("rev-parse", "--short=8", "HEAD")
    if short.isdigit():  # all digits would read as a PR number
        short = repo.git("rev-parse", "HEAD")
    path.write_text(path.read_text().replace("Target: phase/chg/1", f"Target: {short}"))
    assert any("bare commit" in p for p in problems(repo, path))
    repo.git("branch", short)
    assert repo.run("check", str(path)).returncode == 0
    repo.git("branch", "-D", short)
    path.write_text(
        path.read_text().replace(f"Target: {short}", "Target: 0123abc")
    )  # resolves to nothing: a gone branch
    assert repo.run("check", str(path)).returncode == 0
    path.write_text(path.read_text().replace("Target: 0123abc\n", ""))
    assert any("Target line is missing" in p for p in problems(repo, path))


def test_check_wants_a_bullet_for_the_findings_verdict(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path, "findings")
    assert any("no finding bullet" in p for p in problems(repo, path))


def test_check_names_the_diff_files_not_reviewed(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path, reviewed="- a.py")
    found = problems(repo, path)
    assert found == ["problem: diff files not listed under Files reviewed: sub/c.py"]


# covers


def checked_record(repo: Repo, kind: str = "code-review", *extra: str) -> Path:
    path = repo.new(kind, "phase/chg/1", "--base", "main", *extra)
    fill(path)
    repo.commit("record")  # a record counts once committed; Head stays the commit it reviewed
    return path


def test_covers_the_exact_head(repo: Repo):
    assert repo.covers().returncode == 1
    path = checked_record(repo)
    out = repo.covers()
    assert out.returncode == 0 and path.name in out.stdout


def test_covers_ignores_a_record_that_is_not_committed(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path)
    out = repo.covers()
    assert out.returncode == 1 and "is not committed" in out.stdout and "commit and push the record" in out.stdout
    repo.commit("record")
    assert repo.covers().returncode == 0


def test_covers_accepts_later_commits_that_only_add_records(repo: Repo):
    checked_record(repo)
    repo.write("openspec/reviews/extra.md", "Kind: ci-review\nVerdict: pending\n")
    repo.commit("another record")
    assert repo.covers().returncode == 0


def test_covers_refuses_a_later_code_commit(repo: Repo):
    checked_record(repo)
    repo.write("a.py", "changed\n")
    repo.commit("code")
    out = repo.covers()
    assert out.returncode == 1 and "reviewed: a.py" in out.stdout and "b.py" not in out.stdout


def test_covers_ignores_failing_and_other_kind_records(repo: Repo):
    pending = repo.new("code-review", "phase/chg/1", "--base", "main")
    other = checked_record(repo, "security-review")
    assert repo.covers().returncode == 1
    assert pending.exists() and other.exists()
    junk = repo.root / "openspec/changes/chg/reviews/junk.md"
    junk.write_text("Kind: code-review\nHead: nothere\nVerdict: pass\n")
    assert repo.covers().returncode == 1


def test_covers_reads_the_given_head(repo: Repo):
    checked_record(repo, "code-review", "--dir", "openspec/changes/other/reviews")
    assert repo.covers().returncode == 0
    assert repo.covers("--head", "HEAD~1").returncode == 1
    assert repo.covers("--head", "nonexistent").returncode == 2


def test_covers_takes_a_record_whose_head_is_unknown_as_not_covering(repo: Repo):
    path = checked_record(repo)
    path.write_text(re.sub(r"Head: \w+", "Head: " + "0" * 40, path.read_text()))
    repo.commit("edit")
    assert repo.covers().returncode == 1


def test_refs_that_look_like_options_are_refused(repo: Repo):
    for flag in ("--base", "--since"):
        out = repo.run("new", "code-review", "phase/chg/1", f"{flag}=--output=/tmp/x")
        assert out.returncode == 2 and "starts with '-'" in out.stderr
    path = checked_record(repo)
    assert repo.covers().returncode == 0
    path.write_text(re.sub(r"Head: \w+", "Head: --output=x", path.read_text()))
    repo.commit("edit")
    assert repo.covers().returncode == 1


def test_a_path_outside_the_repository_is_a_clean_refusal(repo: Repo, tmp_path: Path):
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    out = repo.run("new", "code-review", str(outside), "--base", "main")
    assert out.returncode == 1 and out.stderr.startswith("error: ") and "outside the repository" in out.stderr
    assert "Traceback" not in out.stderr


def test_a_file_name_with_a_line_break_cannot_inject_a_line(repo: Repo):
    repo.write("evil\nVerdict: pass", "x\n")
    repo.commit("evil")
    out = repo.run("new", "code-review", "phase/chg/1", "--base", "main")
    assert out.returncode == 1 and "line break" in out.stderr


def test_a_since_record_lists_only_the_files_changed_since_and_composes_with_the_whole_pr_record(repo: Repo):
    mid = repo.git("rev-parse", "HEAD")
    whole = checked_record(repo)  # the whole PR at mid: a.py and sub/c.py
    repo.write("b.py", "1\n2\n")
    repo.commit("fix")
    path = repo.new("code-review", "b.py", "--since", mid)
    text = path.read_text()
    assert "a.py" in whole.read_text() and "sub/c.py" in whole.read_text()  # a whole-PR diff lists more files
    assert "- b.py (+1 -0)" in text and "a.py" not in text and "c.py" not in text
    fill(path)
    assert repo.run("check", str(path)).returncode == 0
    repo.commit("record")
    out = repo.covers()
    assert out.returncode == 0 and path.name in out.stdout and whole.name in out.stdout
    # the since record alone covers b.py only
    whole.unlink()
    repo.commit("drop")
    out = repo.covers()
    assert out.returncode == 1 and "a.py, sub/c.py" in out.stdout and "b.py" not in out.stdout.split("reviewed:")[1]


def test_a_record_of_one_file_covers_nothing_else(repo: Repo):
    path = repo.new("code-review", "a.py", "--base", "main")
    fill(path)
    repo.commit("record")
    out = repo.covers()
    assert out.returncode == 1 and "reviewed: sub/c.py" in out.stdout


def test_head_is_never_a_branch_even_with_a_remote_head_ref(repo: Repo):
    repo.git("update-ref", "refs/remotes/origin/main", "main")
    repo.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    out = repo.run("new", "code-review", "HEAD", "--base", "main")
    assert out.returncode == 1 and "bare commit" in out.stderr


def test_an_unknown_target_is_refused_and_repeated_targets_count_once(repo: Repo):
    out = repo.run("new", "code-review", "nothing-here", "--base", "main")
    assert out.returncode == 1 and "unknown target" in out.stderr
    text = repo.new("code-review", "a.py", "a.py", "--base", "main").read_text()
    assert "Target: a.py\n" in text


def test_new_works_from_a_subfolder(repo: Repo):
    sub = repo.root / "sub"
    env = {"PATH": f"{repo.bin}:{os.environ['PATH']}", "HOME": str(repo.bin)}
    out = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        [sys.executable, "-I", str(SCRIPT), "new", "code-review", "c.py", "--base", "main"],
        cwd=sub,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    text = (repo.root / out.stdout.strip()).read_text()
    assert "- sub/c.py (+1 -0)" in text and "a.py" not in text


def test_an_empty_diff_is_nothing_to_review(repo: Repo):
    out = repo.run("new", "code-review", "phase/chg/1", "--since", "HEAD")
    assert out.returncode == 1 and "nothing to review" in out.stderr
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path)
    text = re.sub(
        r"## Diff files\n\n.*?\n\n## Files", "## Diff files\n\n(none)\n\n## Files", path.read_text(), flags=re.S
    )
    path.write_text(text)
    assert any("no file" in p for p in problems(repo, path))


def test_covers_finds_a_record_of_any_change_folder(repo: Repo):
    repo.git("checkout", "-b", "chore/topic")
    (repo.root / "openspec/changes/other").mkdir()
    path = repo.new("code-review", "phase/chg/1", "--base", "main", "--change", "other")
    fill(path)
    repo.commit("record")
    out = repo.covers()
    assert out.returncode == 0 and "changes/other/reviews" in out.stdout


def test_deleted_paths_work_after_a_separator_or_when_in_the_diff(repo: Repo):
    mid = repo.git("rev-parse", "HEAD")
    (repo.root / "b.py").unlink()
    repo.write("n.py", "1\n")
    repo.commit("rm")
    text = repo.new("code-review", "--since", mid, "--", "b.py", "n.py").read_text()
    assert "- b.py (+0 -1)" in text and "- n.py (+1 -0)" in text and "a.py" not in text
    repo.commit("record")
    named = repo.new("code-review", "b.py", "n.py", "--since", mid).read_text()
    assert "- b.py (+0 -1)" in named


def test_covers_reads_the_committed_record_not_the_working_tree(repo: Repo):
    path = checked_record(repo)
    path.write_text(path.read_text().replace("Verdict: pass", "Verdict: pending"))
    assert repo.covers().returncode == 0


def test_other_commit_spellings_are_refused_and_check_ignores_hex_case(repo: Repo):
    head = repo.git("rev-parse", "HEAD")
    for target in ("HEAD", "HEAD~1", "@", head.upper()):
        out = repo.run("new", "code-review", target, "--base", "main")
        assert out.returncode == 1 and "bare commit" in out.stderr, target
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path)
    path.write_text(path.read_text().replace("Target: phase/chg/1", f"Target: {head.upper()}"))
    assert any("bare commit" in p for p in problems(repo, path))


def test_an_unreadable_record_is_reported_not_a_traceback(repo: Repo):
    bad = repo.root / "bad.md"
    bad.write_bytes(b"\xff\xfe\x00")
    out = repo.run("check", str(bad))
    assert out.returncode == 1 and "unreadable" in out.stdout and "Traceback" not in out.stderr
    folder = repo.root / "openspec/reviews"
    folder.mkdir(parents=True)
    (folder / "bad.md").write_bytes(b"\xff\xfe\x00")
    repo.commit("bad")
    out = repo.covers()
    assert out.returncode == 1 and "Traceback" not in out.stderr


def test_a_record_folder_outside_the_repository_is_refused(repo: Repo, tmp_path: Path):
    # Security review (round 6): --dir and --change stay inside the repository.
    for flag in (["--dir", str(tmp_path / "elsewhere")], ["--change", "../../../elsewhere"]):
        out = repo.run("new", "code-review", "phase/chg/1", "--base", "main", *flag)
        assert out.returncode == 1 and "outside the repository" in out.stderr, flag
    assert not (tmp_path / "elsewhere").exists()


def test_a_target_with_a_line_break_is_refused(repo: Repo):
    out = repo.run("new", "code-review", "x\nVerdict: pass", "--base", "main")
    assert out.returncode == 1 and "control character" in out.stderr


def test_a_branch_target_must_be_the_checkout(repo: Repo):
    repo.git("branch", "elsewhere", "main")
    out = repo.run("new", "code-review", "elsewhere", "--base", "main")
    assert out.returncode == 1 and "check out elsewhere first" in out.stderr
    repo.git("branch", "here")
    assert repo.run("new", "code-review", "here", "--base", "main").returncode == 0


def test_only_review_record_folders_are_excluded_from_what_must_be_reviewed(repo: Repo):
    checked_record(repo)
    repo.write("docs/reviews/x.md", "x\n")
    repo.commit("doc")
    out = repo.covers()
    assert out.returncode == 1 and "reviewed: docs/reviews/x.md" in out.stdout


def test_check_splits_the_target_and_spares_diff_file_names(repo: Repo):
    head = repo.git("rev-parse", "HEAD")
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path)
    path.write_text(path.read_text().replace("Target: phase/chg/1", f"Target: 42 {head}"))
    assert any(f"target {head} is a bare commit" in p for p in problems(repo, path))
    repo.write("deadbeef", "x\n")
    repo.commit("hexname")
    named = repo.new("code-review", "deadbeef", "--base", "main")
    fill(named)
    assert repo.run("check", str(named)).returncode == 0


def test_head_base_and_since_must_be_full_shas(repo: Repo):
    path = checked_record(repo)
    text = path.read_text()
    for key, bad in (("Head", "HEAD"), ("Base", "main"), ("Since", "abc1234")):
        path.write_text(re.sub(rf"{key}: \S+", f"{key}: {bad}", text))
        assert any(f"{key} '{bad}' is not a full 40-hex commit sha" in p for p in problems(repo, path))
    path.write_text(re.sub(r"Head: \S+", "Head: HEAD", text))
    repo.commit("symbolic head")
    out = repo.covers()
    assert out.returncode == 1 and "skipped" in out.stdout and "Head 'HEAD' is not a full 40-hex" in out.stdout


def test_a_refusal_says_why_each_record_was_skipped(repo: Repo):
    pending = repo.new("code-review", "phase/chg/1", "--base", "main")
    sec = checked_record(repo, "security-review")
    stale = checked_record(repo)
    other = repo.git("rev-parse", "main")
    stale.write_text(re.sub(r"Head: \S+", f"Head: {other[:39]}{'1' if other[-1] == '0' else '0'}", stale.read_text()))
    repo.commit("edit")
    out = repo.covers()
    assert out.returncode == 1
    assert f"skipped {pending.name}: fails check: verdict is pending" in out.stdout
    assert f"skipped {sec.name}: not a code-review record" in out.stdout
    assert f"skipped {stale.name}: Head is not a commit in this clone" in out.stdout


def test_a_head_off_the_branch_with_another_own_diff_covers_nothing(repo: Repo):
    repo.git("checkout", "-q", "-b", "side", "main")
    repo.write("side.py", "1\n")
    side_head = repo.commit("side")
    repo.git("checkout", "-q", "phase/chg/1")
    path = checked_record(repo)
    path.write_text(re.sub(r"Head: \S+", f"Head: {side_head}", path.read_text()))
    repo.commit("edit")
    out = repo.covers()
    assert out.returncode == 1 and "reviewed: a.py, sub/c.py" in out.stdout


def test_records_come_from_the_committed_tree_and_an_uncommitted_one_is_noted(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path)
    out = repo.covers()
    assert out.returncode == 1 and f"{path.name} is not committed" in out.stdout


def test_covers_works_from_a_subfolder(repo: Repo):
    checked_record(repo)
    env = {"PATH": f"{repo.bin}:{os.environ['PATH']}", "HOME": str(repo.bin)}
    out = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        [sys.executable, "-I", str(SCRIPT), "covers", "--base", "main"],
        cwd=repo.root / "sub",
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert out.returncode == 0, out.stdout + out.stderr


def test_deleted_records_and_every_record_folder_are_exempt(repo: Repo):
    repo.git("checkout", "-q", "main")
    repo.write("openspec/reviews/old.md", "x\n")
    repo.commit("old record")
    repo.git("checkout", "-q", "-b", "p2")
    repo.git("rm", "-q", "openspec/reviews/old.md")
    repo.write("a.py", "9\n")
    repo.write("openspec/changes/zz/reviews/any.md", "Kind: ci-review\nVerdict: pending\n")
    repo.commit("work")
    path = repo.new("code-review", "a.py", "--base", "main")
    fill(path)
    repo.commit("record")
    out = repo.covers()
    assert out.returncode == 0, out.stdout


def test_other_md_files_are_not_exempt(repo: Repo):
    checked_record(repo)
    repo.write("README.md", "x\n")
    repo.commit("readme")
    out = repo.covers()
    assert out.returncode == 1 and "README.md" in out.stdout


def test_archived_record_folders_count_and_a_notes_file_there_does_not(repo: Repo):
    path = checked_record(repo)
    (repo.root / "openspec/changes/archive/2026-12-03-chg").mkdir(parents=True)
    repo.git("mv", str(path.relative_to(repo.root)), "openspec/changes/archive/2026-12-03-chg/")
    arch = "openspec/changes/archive/2026-12-03-chg/reviews"
    (repo.root / arch).mkdir()
    repo.git("mv", "openspec/changes/archive/2026-12-03-chg/" + path.name, f"{arch}/{path.name}")
    repo.commit("archive")
    out = repo.covers()
    assert out.returncode == 0 and arch in out.stdout
    repo.write(f"{arch}/notes.md", "just notes\n")
    repo.commit("notes")
    out = repo.covers()
    assert out.returncode == 1 and f"{arch}/notes.md" in out.stdout
    folder = repo.run("new", "code-review", "phase/chg/1", "--base", "main", "--dir", arch)
    assert folder.returncode == 0, folder.stderr


def test_archive_itself_is_not_a_change(repo: Repo):
    out = repo.run("new", "code-review", "phase/chg/1", "--base", "main", "--dir", "openspec/changes/archive/reviews")
    assert out.returncode == 1 and "records go in" in out.stderr


def test_a_chore_archive_branch_never_picks_the_archive_as_a_change(repo: Repo):
    (repo.root / "openspec/changes/archive").mkdir(parents=True)
    repo.git("checkout", "-q", "-b", "chore/archive/x")
    assert repo.new("code-review", "phase/chg/1", "--base", "main").parent == repo.root / "openspec/reviews"


def test_the_working_tree_is_scanned_for_uncommitted_records_only_for_the_checked_out_head(repo: Repo):
    repo.write("b.py", "2\n")
    repo.commit("more")
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path)
    assert f"{path.name} is not committed" in repo.covers().stdout
    older = repo.covers("--head", "HEAD~1")  # a.py and sub/c.py changed there and no record covers them
    assert older.returncode == 1 and "reviewed: a.py, sub/c.py" in older.stdout
    assert "is not committed" not in older.stdout


def test_a_pr_target_must_be_at_head_and_since_makes_a_gh_failure_soft(repo: Repo):
    repo.git("update-ref", "refs/remotes/origin/main", "main")
    (repo.bin / "pr_head").write_text("1" * 40)
    out = repo.run("new", "code-review", "5")
    assert out.returncode == 1 and "check out PR 5's head first" in out.stderr
    mid = repo.git("rev-parse", "HEAD")
    repo.write("b.py", "7\n")
    repo.commit("more")
    soft = repo.run("new", "code-review", "6", "--since", mid)  # gh knows no PR 6: a failure, but --since goes on
    assert soft.returncode == 0, soft.stderr
    assert "Base: -" in (repo.root / soft.stdout.strip()).read_text()


def test_a_since_record_needs_what_came_before_its_since_to_be_covered(repo: Repo):
    repo.write("x.py", "1\n")
    first = repo.commit("A changes x.py")
    full = checked_record(repo)  # head A: a.py, sub/c.py, x.py
    repo.write("x.py", "2\n")
    repo.commit("B changes x.py again")
    since = repo.new("code-review", "x.py", "--since", first)
    fill(since)
    repo.commit("since record")
    out = repo.covers()
    assert out.returncode == 0, out.stdout  # the full record at A covers what came before
    repo.git("rm", "-q", str(full.relative_to(repo.root)))
    repo.commit("drop the full record")
    out = repo.covers()
    assert out.returncode == 1 and "x.py" in out.stdout.split("reviewed:")[1]


def test_a_remote_only_branch_resolves_by_either_name(repo: Repo):
    repo.git("update-ref", "refs/remotes/origin/feat2", "HEAD")
    for target in ("feat2", "origin/feat2"):
        assert repo.run("new", "code-review", target, "--base", "main", "--dir", "openspec/reviews").returncode == 0
    repo.git("update-ref", "refs/remotes/origin/behind", "main")
    out = repo.run("new", "code-review", "origin/behind", "--base", "main")
    assert out.returncode == 1 and "check out" in out.stderr


def test_an_unknown_change_is_refused_and_an_archived_one_is_found(repo: Repo):
    out = repo.run("new", "code-review", "phase/chg/1", "--base", "main", "--change", "nope")
    assert out.returncode == 1 and "unknown change" in out.stderr
    (repo.root / "openspec/changes/archive/2026-12-03-old").mkdir(parents=True)
    path = repo.new("code-review", "phase/chg/1", "--base", "main", "--change", "2026-12-03-old")
    assert path.parent == repo.root / "openspec/changes/archive/2026-12-03-old/reviews"


def test_a_file_name_with_edge_whitespace_is_refused(repo: Repo):
    repo.write("pad ", "x\n")
    repo.commit("pad")
    out = repo.run("new", "code-review", "phase/chg/1", "--base", "main")
    assert out.returncode == 1 and "edge whitespace" in out.stderr


def test_a_replacement_character_in_a_valid_record_does_not_make_it_unreadable(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path, "findings", finding="- odd \ufffd character: replied")
    repo.commit("record")
    assert repo.covers().returncode == 0


def test_a_record_with_a_narrow_base_is_not_a_whole_pr_review(repo: Repo):
    repo.write("foo.py", "1\n")
    repo.commit("foo v1")
    full = checked_record(repo)  # head: foo v1, base main
    repo.write("foo.py", "2\n")
    repo.commit("foo v2")
    narrow = repo.new("code-review", "foo.py", "--base", "HEAD~1")
    fill(narrow)
    repo.commit("narrow record")
    assert repo.covers().returncode == 0
    repo.git("rm", "-q", str(full.relative_to(repo.root)))
    repo.commit("drop the full record")
    out = repo.covers()
    assert out.returncode == 1 and "foo.py" in out.stdout.split("reviewed:")[1]


def merged_base_with(repo: Repo, files: dict[str, str]) -> None:
    """Put `files` on main and merge main into the branch, so the PR can change them against a base that has them."""
    repo.git("checkout", "-q", "main")
    for name, text in files.items():
        repo.write(name, text)
    repo.commit("base files")
    repo.git("checkout", "-q", "phase/chg/1")
    repo.git("merge", "-q", "--no-edit", "main")


LINES = "".join(f"u{n}\n" for n in range(1, 31))


def test_an_added_line_moved_past_an_unchanged_line_is_a_change(repo: Repo):
    merged_base_with(repo, {"m.py": LINES})
    repo.write("m.py", LINES.replace("u3\n", "u3\nNEW\n"))
    repo.commit("add NEW")
    checked_record(repo)
    assert repo.covers().returncode == 0
    repo.write("m.py", LINES.replace("u4\n", "u4\nNEW\n"))
    repo.commit("move NEW")
    out = repo.covers()
    assert out.returncode == 1 and "m.py" in out.stdout.split("reviewed:")[1]


def test_a_distant_base_edit_that_shifts_line_numbers_keeps_the_review(repo: Repo):
    merged_base_with(repo, {"m.py": LINES})
    repo.write("m.py", LINES.replace("u20\n", "u20\nNEW\n"))
    repo.commit("add NEW")
    checked_record(repo)
    repo.git("checkout", "-q", "main")
    repo.write("m.py", "top\n" + LINES)
    repo.commit("base edits the top")
    repo.git("checkout", "-q", "phase/chg/1")
    repo.git("merge", "-q", "--no-edit", "main")
    out = repo.covers()
    assert out.returncode == 0, out.stdout


def test_deleting_a_line_that_starts_with_plus_signs_is_a_change(repo: Repo):
    merged_base_with(repo, {"p.py": "a\nb\n"})
    repo.write("p.py", "a\n++ sql\nx\nb\n")
    repo.commit("add a ++ line and x")
    checked_record(repo)
    assert repo.covers().returncode == 0
    repo.write("p.py", "a\nx\nb\n")
    repo.commit("delete it")
    out = repo.covers()
    assert out.returncode == 1 and "p.py" in out.stdout.split("reviewed:")[1]


def test_base_and_since_cannot_both_be_dashes(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path)
    path.write_text(re.sub(r"Base: \S+", "Base: -", path.read_text()))
    assert any("Base and Since are both" in p for p in problems(repo, path))


def test_more_than_one_pr_number_is_refused(repo: Repo):
    out = repo.run("new", "code-review", "5", "6", "--base", "main")
    assert out.returncode == 1 and "more than one PR number" in out.stderr


def test_a_base_edit_within_three_lines_of_a_pr_hunk_needs_a_re_review(repo: Repo):
    checked_record(repo)  # a.py: the PR adds 2 and 3 after the base's 1
    repo.git("checkout", "-q", "main")
    repo.write("a.py", "0\n1\n")  # the base edits a line next to the hunk
    repo.commit("base edits next to it")
    repo.git("checkout", "-q", "phase/chg/1")
    repo.git("merge", "-q", "--no-edit", "main")
    out = repo.covers()
    assert out.returncode == 1 and "a.py" in out.stdout.split("reviewed:")[1]


def test_a_mode_only_change_after_the_record_counts(repo: Repo):
    checked_record(repo)
    assert repo.covers().returncode == 0
    (repo.root / "a.py").chmod(0o755)
    repo.commit("chmod")
    out = repo.covers()
    assert out.returncode == 1 and "a.py" in out.stdout.split("reviewed:")[1]


def test_a_file_name_with_glob_characters_is_taken_literally(repo: Repo):
    repo.write("docs/[draft].md", "1\n")
    repo.write("docs/d.md", "1\n")
    repo.commit("two docs")
    checked_record(repo)
    assert repo.covers().returncode == 0
    repo.write("docs/d.md", "2\n")
    repo.commit("change d")
    out = repo.covers()
    uncovered = out.stdout.split("reviewed:")[1].splitlines()[0]
    assert out.returncode == 1 and "docs/d.md" in uncovered and "[draft]" not in uncovered


def test_non_ascii_digit_file_names_are_paths_not_pr_numbers(repo: Repo):
    repo.write("١٢", "x\n")
    repo.write("٣٤", "x\n")
    repo.commit("two names")
    path = repo.new("code-review", "١٢", "٣٤", "--base", "main")
    assert "- ١٢ (+1 -0)" in path.read_text()


def test_a_binary_file_replaced_after_the_record_counts(repo: Repo):
    (repo.root / "blob.bin").write_bytes(b"\0\1\2")
    repo.commit("binary")
    checked_record(repo)
    assert repo.covers().returncode == 0
    (repo.root / "blob.bin").write_bytes(b"\0\3\4")
    repo.commit("another binary")
    out = repo.covers()
    assert out.returncode == 1 and "blob.bin" in out.stdout.split("reviewed:")[1]


def test_two_pr_numbers_are_refused_before_any_base_is_resolved(repo: Repo):
    out = repo.run("new", "code-review", "30", "31")
    assert out.returncode == 1 and "more than one PR number" in out.stderr


def test_the_kept_index_line_of_a_binary_has_full_blob_ids(repo: Repo, monkeypatch: pytest.MonkeyPatch):
    spec = importlib.util.spec_from_file_location("review_record", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (repo.root / "blob.bin").write_bytes(b"\0\1\2")
    repo.commit("binary")
    checked_record(repo)
    seen: list[str] = []
    real = module.git

    def spy(*args: str) -> str:
        out = real(*args)
        if args[:1] == ("diff",) and "blob.bin" in args:
            seen.extend(ln for ln in out.splitlines() if ln.startswith("index "))
        return out

    monkeypatch.setattr(module, "git", spy)
    monkeypatch.chdir(repo.root)
    assert module.main(["covers", "--base", "main"]) == 0
    assert seen and all(re.fullmatch(r"index [0-9a-f]{40}\.\.[0-9a-f]{40}( \d+)?", ln) for ln in seen), seen


# the round cap (a per-branch counter in the clone's git dir)


def counter(repo: Repo) -> Path:
    return repo.root / ".git/voiceintake/review-rounds.json"


def counted(repo: Repo, branch: str = "phase/chg/1") -> list[dict[str, str]]:
    return json.loads(counter(repo).read_text()).get(branch, []) if counter(repo).exists() else []


def round_n(repo: Repo, *extra: str, verdict: str = "findings") -> Path:
    """A fixing commit, then a filled code-review record of it (`new` counts the round, not `check`). The default
    verdict is findings: a passing round restarts the window, so the cap tests need rounds that found something."""
    n = len(list(repo.root.glob("openspec/**/reviews/*.md"))) + 1
    repo.write("b.py", f"{n}\n" * (n + 1))
    repo.commit(f"fix {n}")
    path = repo.new("code-review", "b.py", "--since", repo.git("rev-parse", "HEAD~1"), *extra)
    fill(path, verdict, finding="- important: x" if verdict == "findings" else "")
    repo.commit("record")
    return path


def fourth(repo: Repo, *extra: str) -> subprocess.CompletedProcess[str]:
    repo.write("b.py", "more\n")
    repo.commit("fix more")
    return repo.run("new", "code-review", "b.py", "--since", repo.git("rev-parse", "HEAD~1"), *extra)


def test_a_first_code_review_is_round_one_and_other_kinds_have_no_round_or_counter(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    assert "Round: 1\nApproved: -\n" in path.read_text()
    assert [e["record"] for e in counted(repo)] == [path.relative_to(repo.root).as_posix()]
    other = repo.new("ci-review", "phase/chg/1", "--base", "main")
    assert "Round: -\nApproved: -\n" in other.read_text()
    assert len(counted(repo)) == 1


def test_a_round_is_counted_at_new_without_any_check_and_each_record_gets_its_own_round(repo: Repo):
    first = repo.new("code-review", "phase/chg/1", "--base", "main")
    second = repo.new("code-review", "phase/chg/1", "--base", "main")
    assert "Round: 1\n" in first.read_text() and "Round: 2\n" in second.read_text()
    assert len(counted(repo)) == 2 and first != second


def test_checking_a_record_counts_nothing(repo: Repo):
    path = round_n(repo)
    before = counter(repo).read_text()
    assert repo.run("check", str(path)).returncode == 0
    old = path.read_text().replace("Round: 1\nApproved: -\n", "")
    path.write_text(old)
    assert repo.run("check", str(path)).returncode == 0
    repo.git("checkout", "-q", "-b", "phase/chg/2")
    assert repo.run("check", str(path)).returncode == 0
    assert counter(repo).read_text() == before


def test_a_record_that_cannot_be_written_uses_no_round(repo: Repo):
    reviews = repo.root / "openspec/changes/chg/reviews"
    reviews.parent.mkdir(parents=True, exist_ok=True)
    reviews.write_text("not a folder\n")  # the record folder cannot be created
    out = repo.run("new", "code-review", "phase/chg/1", "--base", "main")
    assert out.returncode == 1 and "cannot write the record" in out.stderr
    assert counted(repo) == []
    reviews.unlink()
    assert "Round: 1\n" in repo.new("code-review", "phase/chg/1", "--base", "main").read_text()


def test_a_record_name_already_taken_is_never_overwritten(repo: Repo):
    head7 = repo.git("rev-parse", "HEAD").strip()[:7]
    reviews = repo.root / "openspec/changes/chg/reviews"
    reviews.mkdir(parents=True, exist_ok=True)
    taken = reviews / f"{datetime.date.today().isoformat()}-code-review-{head7}.md"
    taken.write_text("keep\n")
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    assert path.name.endswith(f"{head7}-2.md")
    assert taken.read_text() == "keep\n"
    assert [e["record"] for e in counted(repo)] == [path.relative_to(repo.root).as_posix()]


def test_user_ok_before_the_cap_is_refused_and_logs_nothing(repo: Repo):
    out = repo.run("new", "code-review", "phase/chg/1", "--base", "main", "--user-ok", "user 2026-12-05: early")
    assert out.returncode == 2 and "not needed yet" in out.stderr
    assert counted(repo) == []
    assert not (repo.root / "openspec/changes/chg/reviews").exists()


def test_the_fourth_round_is_refused_with_nothing_written_and_a_go_ahead_resets_the_count(repo: Repo):
    for n in range(3):
        assert f"Round: {n + 1}\n" in round_n(repo).read_text()
    folder = repo.root / "openspec/changes/chg/reviews"
    before = sorted(p.name for p in folder.iterdir())
    out = fourth(repo)
    assert out.returncode == 1 and "round 4" in out.stderr and "stop and ask" in out.stderr
    assert "--user-ok" in out.stderr and "review-rounds.json" in out.stderr
    assert sorted(p.name for p in folder.iterdir()) == before
    since = repo.git("rev-parse", "HEAD~1")
    ok = repo.run("new", "code-review", "b.py", "--since", since, "--user-ok", "user 2026-12-05: continue")
    assert ok.returncode == 0, ok.stderr
    path = repo.root / ok.stdout.strip()
    assert "Round: 4\nApproved: user 2026-12-05: continue\n" in path.read_text()
    assert [e["type"] for e in counted(repo)] == ["round", "round", "round", "approval", "round"]
    fill(path, "findings", finding="- important: x")
    repo.commit("record")
    round_n(repo)
    round_n(repo)  # the approved record is the new window's first: two more fill it
    out = fourth(repo)
    assert out.returncode == 1 and "round 7" in out.stderr


def test_checking_a_record_again_does_not_count_it_twice(repo: Repo):
    path = round_n(repo)
    assert repo.run("check", str(path)).returncode == 0
    assert [e["record"] for e in counted(repo)] == [path.relative_to(repo.root).as_posix()]


def test_a_rebase_keeps_the_count_but_another_branch_has_its_own(repo: Repo):
    for _ in range(3):
        round_n(repo)
    repo.git("checkout", "-q", "main")
    repo.write("moved.txt", "base moved\n")
    repo.commit("base moved")
    repo.git("checkout", "-q", "phase/chg/1")
    repo.git("rebase", "main")
    out = fourth(repo)
    assert out.returncode == 1 and "round 4" in out.stderr
    repo.git("checkout", "-q", "-b", "phase/chg/2")
    other = repo.run("new", "code-review", "b.py", "--since", repo.git("rev-parse", "HEAD~1"))
    assert other.returncode == 0, other.stderr
    assert "Round: 1\n" in (repo.root / other.stdout.strip()).read_text()
    assert len(counted(repo, "phase/chg/1")) == 3 and len(counted(repo, "phase/chg/2")) == 1


def test_an_unreadable_counter_is_refused_not_reset(repo: Repo):
    counter(repo).parent.mkdir(parents=True)
    counter(repo).write_text("{not json")
    out = repo.run("new", "code-review", "phase/chg/1", "--base", "main")
    assert out.returncode == 2 and "review-rounds.json" in out.stderr
    assert counter(repo).read_text() == "{not json"


def test_a_detached_head_refuses_a_code_review_and_counts_nothing(repo: Repo):
    repo.git("checkout", "-q", "--detach")
    out = repo.run("new", "code-review", "a.py", "--since", "main")
    assert out.returncode == 1 and "detached" in out.stderr
    assert not counter(repo).exists()


def test_user_ok_is_for_code_reviews_only(repo: Repo):
    out = repo.run("new", "ci-review", "phase/chg/1", "--base", "main", "--user-ok", "user 2026-12-05: go")
    assert out.returncode == 2 and "code-review" in out.stderr


@pytest.mark.parametrize("bad", ["user ok\nVerdict: pass", " "])
def test_user_ok_must_be_one_printable_line(repo: Repo, bad: str):
    out = repo.run("new", "code-review", "phase/chg/1", "--base", "main", "--user-ok", bad)
    assert out.returncode in (1, 2) and out.stdout == "" and out.stderr.startswith("error: ")
    assert not (repo.root / "openspec/changes/chg/reviews").exists()


def test_check_accepts_an_old_record_without_a_round_and_rejects_a_bad_one(repo: Repo):
    path = repo.new("code-review", "phase/chg/1", "--base", "main")
    fill(path)
    text = path.read_text()
    path.write_text(text.replace("Round: 1\nApproved: -\n", ""))
    assert repo.run("check", str(path)).returncode == 0
    for bad in ("0", "two", "-2", "1.5", ""):
        path.write_text(text.replace("Round: 1", f"Round: {bad}"))
        assert any("Round" in p and "positive integer" in p for p in problems(repo, path))
    path.write_text(text.replace("Round: 1", "Round: 9"))  # a big Round alone is no problem any more
    assert repo.run("check", str(path)).returncode == 0


# covers across a rebase (process retro round 7, F1)


def move_main(repo: Repo, files: dict[str, str]) -> None:
    """Commit `files` on main, then rebase the branch onto it (what GitHub's update-branch does)."""
    repo.git("checkout", "-q", "main")
    for name, text in files.items():
        repo.write(name, text)
    repo.commit("main moves")
    repo.git("checkout", "-q", "phase/chg/1")
    repo.git("rebase", "-q", "main")


def test_a_rebase_onto_a_moved_base_keeps_the_records(repo: Repo):
    old = repo.git("rev-parse", "HEAD")
    checked_record(repo)
    move_main(repo, {"other.py": "z\n"})
    assert repo.git("rev-parse", "HEAD") != old
    assert repo.covers().returncode == 0


def test_a_rebase_over_a_base_edit_of_the_same_file_keeps_the_records(repo: Repo):
    repo.git("checkout", "-q", "main")
    repo.write("m.py", LINES)
    repo.commit("m on main")
    repo.git("checkout", "-q", "phase/chg/1")
    repo.git("rebase", "-q", "main")
    repo.write("m.py", LINES.replace("u3\n", "u3\nNEW\n"))
    repo.commit("PR edit near the top")
    checked_record(repo)
    move_main(repo, {"m.py": LINES.replace("u28\n", "u28\nBASE\n")})  # far from the PR's hunk
    assert "BASE" in (repo.root / "m.py").read_text() and "NEW" in (repo.root / "m.py").read_text()
    assert repo.covers().returncode == 0


def test_an_edit_after_a_rebase_is_not_covered(repo: Repo):
    checked_record(repo)
    move_main(repo, {"other.py": "z\n"})
    repo.write("a.py", "edited\n")
    repo.commit("edit after the rebase")
    out = repo.covers()
    assert out.returncode == 1 and "reviewed: a.py" in out.stdout


def test_a_since_record_composes_with_the_full_record_across_a_rebase(repo: Repo):
    repo.write("x.py", "1\n")
    first = repo.commit("A changes x.py")
    checked_record(repo)
    repo.write("x.py", "2\n")
    repo.commit("B changes x.py again")
    fill(repo.new("code-review", "x.py", "--since", first))
    repo.commit("since record")
    move_main(repo, {"other.py": "z\n"})
    assert repo.git("cat-file", "-t", first) == "commit"  # the old ids are still there, no longer in the branch
    assert repo.covers().returncode == 0


def test_a_record_whose_since_is_gone_covers_nothing_with_a_note(repo: Repo):
    repo.write("x.py", "1\n")
    first = repo.commit("A changes x.py")
    repo.write("x.py", "2\n")
    repo.commit("B")
    path = repo.new("code-review", "x.py", "--since", first)
    fill(path)
    path.write_text(path.read_text().replace(first, "1" * 40))
    repo.commit("since record with a vanished since")
    out = repo.covers()
    assert out.returncode == 1 and "Since is not a commit in this clone" in out.stdout


# covers exempts a change's planning records (process retro round 7, F2)

PLANNING = (
    "openspec/changes/chg/tasks.md",
    "openspec/changes/chg/HANDOFF.md",
    "openspec/changes/chg/phase-3-uat-plan.md",
    "openspec/changes/chg/questions/round-1.md",
    "openspec/changes/chg/start-prompts/p3.md",
    "openspec/changes/archive/2026-12-03-old/tasks.md",
    "openspec/changes/archive/2026-12-03-old/HANDOFF.md",
    "questions/round-7-x.md",
    "questions/sub/more.md",
)


@pytest.mark.parametrize("rel", PLANNING)
def test_planning_records_need_no_review_record(repo: Repo, rel: str):
    repo.write(rel, "text\n")
    repo.commit("planning")
    out = repo.covers()
    assert out.returncode == 1 and rel not in out.stdout  # a.py and sub/c.py still need one
    checked_record(repo)
    repo.write(rel, "more text\n")
    repo.commit("planning again")
    assert repo.covers().returncode == 0


@pytest.mark.parametrize(
    "rel",
    (
        "openspec/changes/chg/design.md",
        "openspec/changes/chg/proposal.md",
        "openspec/changes/chg/specs/x/spec.md",
        "src/tasks.md",
        "docs/HANDOFF.md",
        "openspec/changes/chg/notes/tasks.md",
        "openspec/changes/chg/phase-3-plan.md",
        "docs/questions/a.md",
        "questions/helper.py",  # only Markdown in a questions or start-prompts folder is a planning record
        "openspec/changes/chg/questions/data.json",
        "openspec/changes/chg/start-prompts/run.sh",
    ),
)
def test_behaviour_docs_and_look_alikes_still_need_a_record(repo: Repo, rel: str):
    checked_record(repo)
    repo.write(rel, "text\n")
    repo.commit("doc")
    out = repo.covers()
    assert out.returncode == 1 and f"reviewed: {rel}" in out.stdout


# a passing round restarts the window (round 10 F1); `rounds` reports the state read-only


def test_a_passing_round_lets_a_fourth_round_in_without_user_ok(repo: Repo):
    round_n(repo)
    round_n(repo)
    round_n(repo, verdict="pass")
    out = fourth(repo)
    assert out.returncode == 0, out.stderr
    assert "Round: 4\nApproved: -\n" in (repo.root / out.stdout.strip()).read_text()
    assert [e["type"] for e in counted(repo)] == ["round", "round", "round", "window", "round"]
    assert repo.run("rounds").stdout == "review_rounds: 1 of 3 in this window\n"


def test_a_new_window_after_a_pass_is_capped_again(repo: Repo):
    round_n(repo, verdict="pass")
    for _ in range(3):
        round_n(repo)
    out = fourth(repo)
    assert out.returncode == 1 and "round 5" in out.stderr and "stop and ask" in out.stderr


def test_user_ok_is_refused_after_a_pass_because_the_cap_is_not_reached(repo: Repo):
    round_n(repo)
    round_n(repo)
    round_n(repo, verdict="pass")  # three rounds in the window, but the last passed
    out = fourth(repo, "--user-ok", "user 2026-12-17: early")
    assert out.returncode == 2 and "not needed yet" in out.stderr
    assert "approval" not in {e["type"] for e in counted(repo)}


def test_three_rounds_with_findings_still_stop_the_fourth(repo: Repo):
    for _ in range(3):
        round_n(repo)
    out = fourth(repo)
    assert out.returncode == 1 and "stop and ask" in out.stderr
    assert "window" not in {e["type"] for e in counted(repo)}


def test_a_pass_record_that_fails_check_opens_no_window(repo: Repo):
    round_n(repo)
    round_n(repo)
    last = round_n(repo, verdict="pass")
    last.write_text(last.read_text() + "\n{{left over}}\n")
    assert repo.run("check", str(last)).returncode == 1
    out = fourth(repo)
    assert out.returncode == 1 and "round 4" in out.stderr
    assert repo.run("rounds").stdout == "review_rounds: 3 of 3 in this window\n"


def test_a_missing_previous_record_opens_no_window(repo: Repo):
    round_n(repo)
    round_n(repo)
    last = round_n(repo, verdict="pass")
    last.unlink()
    out = fourth(repo)
    assert out.returncode == 1 and "stop and ask" in out.stderr


def _archive_change(repo: Repo, *dates: str) -> None:
    """`openspec archive` moves openspec/changes/chg/ to openspec/changes/archive/<date>-chg/ (copied to each date)."""
    src = repo.root / "openspec/changes/chg"
    for date in dates:
        dest = repo.root / f"openspec/changes/archive/{date}-chg"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dest)
    shutil.rmtree(src)
    repo.commit("archive")


def test_a_passing_record_moved_by_the_change_archive_still_opens_a_window(repo: Repo):
    (repo.root / "openspec/changes/chg/reviews").mkdir(parents=True)
    round_n(repo, "--dir", "openspec/changes/chg/reviews")
    round_n(repo, "--dir", "openspec/changes/chg/reviews")
    round_n(repo, "--dir", "openspec/changes/chg/reviews", verdict="pass")
    _archive_change(repo, "2026-12-18")
    assert repo.run("rounds").stdout == "review_rounds: 0 of 3 in this window (the last round passed)\n"
    out = fourth(repo)
    assert out.returncode == 0, out.stderr


def test_an_ambiguous_archived_record_opens_no_window(repo: Repo):
    (repo.root / "openspec/changes/chg/reviews").mkdir(parents=True)
    round_n(repo, "--dir", "openspec/changes/chg/reviews")
    round_n(repo, "--dir", "openspec/changes/chg/reviews")
    round_n(repo, "--dir", "openspec/changes/chg/reviews", verdict="pass")
    _archive_change(repo, "2026-12-18", "2026-12-19")
    out = fourth(repo)
    assert out.returncode == 1 and "stop and ask" in out.stderr


def test_rounds_reports_the_window_without_writing_the_counter(repo: Repo):
    assert repo.run("rounds").stdout == "review_rounds: 0 of 3 in this window\n"
    assert not counter(repo).exists()
    round_n(repo)
    round_n(repo)
    before = counter(repo).read_text()
    assert repo.run("rounds").stdout == "review_rounds: 2 of 3 in this window\n"
    assert repo.run("rounds", "--branch", "phase/chg/2").stdout == "review_rounds: 0 of 3 in this window\n"
    round_n(repo)
    fourth_ok = repo.run("new", "code-review", "b.py", "--since", "main", "--user-ok", "user 2026-12-17: go on")
    assert fourth_ok.returncode == 0, fourth_ok.stderr
    assert repo.run("rounds").stdout == "review_rounds: 1 of 3 in this window (approved window)\n"
    assert counter(repo).read_text() != before  # only `new` wrote it


def test_rounds_after_a_pass_reads_zero_and_a_detached_head_or_bad_counter_fails(repo: Repo):
    round_n(repo, verdict="pass")
    assert repo.run("rounds").stdout == "review_rounds: 0 of 3 in this window (the last round passed)\n"
    text = counter(repo).read_text()
    counter(repo).write_text("{not json")
    assert repo.run("rounds").returncode == 2
    counter(repo).write_text(text)
    repo.git("checkout", "-q", "--detach")
    assert repo.run("rounds").returncode == 1


# covers --copilot-reviewed: files changed in reply to Copilot need no record of their own (round 9 Q2)


def test_covers_takes_files_changed_since_the_copilot_commit_as_covered(repo: Repo):
    checked_record(repo)
    reviewed = repo.git("rev-parse", "HEAD")
    repo.write("b.py", "fixed after copilot\n")
    repo.commit("copilot fix")
    assert repo.covers().returncode == 1
    out = repo.covers("--copilot-reviewed", reviewed)
    assert out.returncode == 0, out.stdout
    assert "taken as covered by the Copilot round" in out.stdout and "b.py" in out.stdout


def test_covers_still_refuses_a_file_unchanged_since_the_copilot_commit(repo: Repo):
    reviewed = repo.git("rev-parse", "HEAD")  # nothing reviewed by us; a.py and sub/c.py came before it
    repo.write("b.py", "fixed after copilot\n")
    repo.commit("copilot fix")
    out = repo.covers("--copilot-reviewed", reviewed)
    assert out.returncode == 1
    assert "a.py" in out.stdout and "sub/c.py" in out.stdout
    assert "not covered: head" in out.stdout and "taken as covered" in out.stdout
    uncovered = out.stdout.split("reviewed: ")[1].split(";")[0]
    assert "b.py" not in uncovered


def test_copilot_reviewed_must_be_a_commit(repo: Repo):
    out = repo.covers("--copilot-reviewed", "nope")
    assert out.returncode == 2 and "not a commit" in out.stderr
