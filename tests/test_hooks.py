# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the Claude Code hook scripts in .claude/hooks (round 6 F3, F4, F5).

Each script runs as `python3 -I` with hook JSON on stdin, as the harness runs it.
"""

import errno
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / ".claude" / "hooks"
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def run(
    script: str,
    *args: str,
    data: object | str | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    stdin = data if isinstance(data, str) else json.dumps(data)
    return subprocess.run(  # noqa: S603 -- own script path under -I, no shell
        [sys.executable, "-I", str(HOOKS / script), *args],
        input=stdin if data is not None else "",
        capture_output=True,
        text=True,
        cwd=cwd,
        env={k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"} | (env or {}),
        timeout=60,
        check=False,
    )


def git(cwd: Path, *args: str) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=GIT_ENV, check=True)  # noqa: S603, S607 -- fixed git argv, no shell
    return p.stdout.strip()


def commit(repo: Path, name: str, text: str = "x\n") -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", f"change {name}")


@pytest.fixture(autouse=True)
def no_project_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """In-process calls read CLAUDE_PROJECT_DIR for their roots; the tests choose their own."""
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)


@pytest.fixture(autouse=True)
def private_tmpdir(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """The stop hook keeps its attempt counter under the temp dir; give each test its own."""
    monkeypatch.setenv("TMPDIR", str(tmp_path_factory.mktemp("tmpdir")))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "README.md")
    # A short SHA of digits only reads as a PR number to the hook (CI on PR 51 drew `178669026`): reword until it has a
    # letter, so the commit-target tests do not depend on the hash.
    n = 0
    while git(tmp_path, "rev-parse", "--short=9", "HEAD").isdigit():
        n += 1
        git(tmp_path, "commit", "-q", "--amend", "-m", f"change README.md ({n})")
    return tmp_path


# review_target


def skill_call(cwd: Path, args: str | None, skill: str = "code-review") -> dict:
    tool_input: dict = {"skill": skill}
    if args is not None:
        tool_input["args"] = args
    return {"hook_event_name": "PreToolUse", "tool_name": "Skill", "tool_input": tool_input, "cwd": str(cwd)}


def test_review_target_denies_bare_sha(repo: Path) -> None:
    sha = git(repo, "rev-parse", "HEAD")
    # an all-digit short sha reads as a PR number, by design
    for target in (t for t in (sha, sha[:9]) if not t.isdigit()):
        p = run("review_target.py", data=skill_call(repo, f"low {target} --comment"))
        out = json.loads(p.stdout)["hookSpecificOutput"]
        assert p.returncode == 0
        assert out["permissionDecision"] == "deny"
        assert "review-record.py" in out["permissionDecisionReason"]


def test_review_target_allows_hex_named_branch(repo: Path) -> None:
    git(repo, "branch", "deadbeef")
    p = run("review_target.py", data=skill_call(repo, "high deadbeef"))
    assert (p.returncode, p.stdout) == (0, "")


@pytest.mark.parametrize("args", ["medium 42", "low chore/x src/a.py", "", None, "--max-findings 1234567 12"])
def test_review_target_allows_other_targets(repo: Path, args: str | None) -> None:
    p = run("review_target.py", data=skill_call(repo, args))
    assert (p.returncode, p.stdout) == (0, "")


def test_review_target_ignores_unresolvable_hex_and_other_skills(repo: Path) -> None:
    assert run("review_target.py", data=skill_call(repo, "abcdef1234")).stdout == ""
    sha = git(repo, "rev-parse", "HEAD")
    assert run("review_target.py", data=skill_call(repo, sha, skill="simplify")).stdout == ""


def denied(repo: Path, args: str) -> bool:
    p = run("review_target.py", data=skill_call(repo, args))
    assert p.returncode == 0
    return bool(p.stdout) and json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_review_target_prose_after_the_targets_is_not_checked(repo: Path) -> None:
    sha = git(repo, "rev-parse", "--short=9", "HEAD")
    brief = f"high README.md — worktree /x/wt, branch phase/a/5. Review the last commit after {sha}; HEAD must hold"
    assert not denied(repo, brief)
    assert not denied(repo, f"high 33 #34 README.md prose {sha} HEAD")


def test_review_target_a_commit_among_the_leading_targets_is_denied(repo: Path) -> None:
    sha = git(repo, "rev-parse", "--short=9", "HEAD")
    assert denied(repo, f"high {sha}")
    assert denied(repo, sha)
    assert denied(repo, f"high README.md {sha} then some prose")
    assert denied(repo, "high HEAD")


def test_review_target_flags_and_punctuation_do_not_hide_a_commit(repo: Path) -> None:
    sha = git(repo, "rev-parse", "--short=9", "HEAD")
    for args in (
        f"high --include-nits {sha}",
        f"high -- {sha}",
        f"--max-findings 3 {sha}",
        f"high README.md, {sha}",
        f'high "README.md" {sha}',
        f"high `README.md`; {sha}",
    ):
        assert denied(repo, args), args
    assert not denied(repo, f"high README.md, then prose about {sha}")


def test_review_target_pr_number_branch_and_prose_first_brief_are_allowed(repo: Path) -> None:
    git(repo, "branch", "some/branch")
    assert not denied(repo, "high 33")
    assert not denied(repo, "high #33")
    assert not denied(repo, "high some/branch")
    assert not denied(repo, "high review the tag module for HEAD handling")


@pytest.mark.parametrize("raw", ["", "not json", "[1]", '{"tool_input": null}'])
def test_review_target_garbage_is_silent(raw: str) -> None:
    p = run("review_target.py", data=raw)
    assert (p.returncode, p.stdout) == (0, "")


# after_rebase


def bash_call(repo: Path, command: str, response: dict | None = None) -> dict:
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "tool_response": response or {"stdout": "", "interrupted": False},
        "cwd": str(repo),
    }


def on_feature(repo: Path) -> Path:
    """`repo` on a `feature` branch with one commit, with origin/main at the fork point."""
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    git(repo, "switch", "-q", "-c", "feature")
    commit(repo, "src/feature.py")
    return repo


def advance_base(repo: Path, name: str) -> None:
    """A new commit on main and origin/main, with the branch checked out again afterwards."""
    here = git(repo, "branch", "--show-current") or git(repo, "rev-parse", "HEAD")
    if here == "main":
        raise AssertionError("advance_base needs a branch other than main checked out")
    git(repo, "switch", "-q", "main")
    commit(repo, name, "new\n")
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    git(repo, "switch", "-q", here)


def call(repo: Path, **extra: object) -> dict:
    return {**bash_call(repo, "echo"), "session_id": "s1", **extra}


def reported(repo: Path, **extra: object) -> str:
    p = run("after_rebase.py", data=call(repo, **extra))
    assert p.returncode == 0
    return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"] if p.stdout else ""


def test_after_rebase_first_call_records_then_a_rebase_reports_once(repo: Path) -> None:
    on_feature(repo)
    assert reported(repo) == ""
    advance_base(repo, "AGENTS.md")
    git(repo, "rebase", "-q", "main")
    msg = reported(repo)
    assert "AGENTS.md" in msg
    assert "feature" in msg
    assert str(repo) in msg
    assert reported(repo) == ""


def test_after_rebase_a_merge_of_the_base_also_reports(repo: Path) -> None:
    on_feature(repo)
    reported(repo)
    advance_base(repo, ".claude/skills/x/SKILL.md")
    git(repo, "merge", "-q", "--no-edit", "main")
    assert ".claude/skills/x/SKILL.md" in reported(repo)


def test_after_rebase_product_only_base_change_is_silent(repo: Path) -> None:
    on_feature(repo)
    reported(repo)
    advance_base(repo, "src/other.py")
    git(repo, "rebase", "-q", "main")
    assert reported(repo) == ""
    advance_base(repo, "AGENTS.md")
    git(repo, "rebase", "-q", "main")
    assert "AGENTS.md" in reported(repo)  # the earlier silent move was acknowledged, not lost


def test_after_rebase_without_a_moved_base_nothing_is_reported(repo: Path) -> None:
    on_feature(repo)
    reported(repo)
    commit(repo, "AGENTS.md", "mine\n")  # the branch's own change is not a base change
    assert reported(repo) == ""


@pytest.mark.parametrize("kind", ["main", "spec", "detached", "norepo", "noorigin"])
def test_after_rebase_silent_where_it_has_no_gate(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, kind: str
) -> None:
    on_feature(repo)
    advance_base(repo, "AGENTS.md")
    where = repo
    if kind == "main":
        git(repo, "switch", "-q", "main")
    elif kind == "spec":
        git(repo, "switch", "-q", "-c", "spec/x")
    elif kind == "detached":
        git(repo, "switch", "-q", "--detach")
    elif kind == "norepo":
        where = tmp_path_factory.mktemp("plain")
    else:
        git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert reported(where) == ""
    assert reported(where) == ""


def test_after_rebase_a_move_between_sessions_goes_to_the_next_session(repo: Path) -> None:
    on_feature(repo)
    reported(repo, session_id="A")
    advance_base(repo, "AGENTS.md")  # the user rebases in a terminal between the sessions
    git(repo, "rebase", "-q", "main")
    assert "AGENTS.md" in reported(repo, session_id="B")
    assert reported(repo, session_id="B") == ""
    assert reported(repo, session_id="A") == ""


def test_after_rebase_a_sub_agent_has_its_own_state(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    on_feature(repo)
    reported(repo)  # the main session's baseline
    wt = tmp_path_factory.mktemp("wt") / "sub"
    git(repo, "worktree", "add", "-q", "-b", "subf", str(wt), "main")
    commit(wt, "src/sub.py")
    assert reported(wt, agent_id="sub1") == ""  # first call records silently
    advance_base(repo, "AGENTS.md")
    git(repo, "rebase", "-q", "main")
    git(wt, "rebase", "-q", "main")
    assert "AGENTS.md" in reported(wt, agent_id="sub1")
    assert reported(wt, agent_id="sub1") == ""
    assert "AGENTS.md" in reported(repo)  # the main session's state was not touched
    assert reported(repo, agent_id="sub2") == ""  # another agent in the same worktree starts afresh


def test_after_rebase_an_ordered_pair_beats_commit_dates(repo: Path) -> None:
    on_feature(repo)
    git(repo, "update-ref", "refs/remotes/origin/spec/x", "main")
    reported(repo)
    git(repo, "switch", "-q", "-c", "m1", "main")
    dated_commit(repo, "m.py", "2031-01-01T00:00:00Z")
    git(repo, "switch", "-q", "-c", "s1")
    dated_commit(repo, "AGENTS.md", "2020-01-01T00:00:00Z")  # the descendant is OLDER by date
    git(repo, "update-ref", "refs/remotes/origin/main", "m1")
    git(repo, "update-ref", "refs/remotes/origin/spec/x", "s1")
    git(repo, "switch", "-q", "feature")
    git(repo, "rebase", "-q", "s1")
    assert "AGENTS.md" in reported(repo)


def test_after_rebase_a_recreated_branch_may_get_one_extra_report(repo: Path) -> None:
    on_feature(repo)
    reported(repo)
    git(repo, "switch", "-q", "main")
    commit(repo, "AGENTS.md", "new\n")
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    git(repo, "branch", "-q", "-D", "feature")
    git(repo, "switch", "-q", "-c", "feature")
    commit(repo, "src/again.py")
    assert "AGENTS.md" in reported(repo)  # accepted: the key is only (worktree, branch)
    assert reported(repo) == ""


def test_after_rebase_a_sub_agent_starts_from_the_main_state(repo: Path) -> None:
    on_feature(repo)
    reported(repo)  # the main session's baseline
    advance_base(repo, "AGENTS.md")
    git(repo, "rebase", "-q", "main")
    assert "AGENTS.md" in reported(repo, agent_id="sub1")  # its first call is the one after the rebase
    assert reported(repo, agent_id="sub1") == ""
    assert "AGENTS.md" in reported(repo)  # the main state was only read


def test_after_rebase_group_readable_state_folder_is_fixed(repo: Path) -> None:
    folder = Path(os.environ["TMPDIR"]) / f"after_rebase_{os.getuid()}"
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    on_feature(repo)
    reported(repo)
    assert folder.stat().st_mode & 0o777 == 0o700
    advance_base(repo, "AGENTS.md")
    git(repo, "rebase", "-q", "main")
    assert "AGENTS.md" in reported(repo)


def test_after_rebase_state_folder_that_is_a_link_is_refused(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    target = tmp_path_factory.mktemp("elsewhere")
    (Path(os.environ["TMPDIR"]) / f"after_rebase_{os.getuid()}").symlink_to(target)
    on_feature(repo)
    p = run("after_rebase.py", data=call(repo))
    assert (p.returncode, p.stdout) == (0, "")
    assert "refusing the state folder" in p.stderr
    assert list(target.iterdir()) == []


def test_after_rebase_cli_exits_2_when_git_fails(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = load_after_rebase()
    monkeypatch.setattr(mod, "process_files", lambda *a: None)
    monkeypatch.setattr(sys, "argv", ["after_rebase.py", "--old", "HEAD", "--new", "HEAD"])
    monkeypatch.chdir(repo)
    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code == 2


def test_after_rebase_base_switch_is_silent(repo: Path) -> None:
    on_feature(repo)
    reported(repo)
    git(repo, "update-ref", "refs/remotes/origin/main", git(repo, "rev-list", "--max-parents=0", "main"))
    git(repo, "switch", "-q", "main")
    commit(repo, "AGENTS.md", "new\n")
    git(repo, "switch", "-q", "feature")
    git(repo, "rebase", "-q", "main")
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    assert "AGENTS.md" in reported(repo)  # forward move: reported
    git(repo, "update-ref", "refs/remotes/origin/main", git(repo, "rev-list", "--max-parents=0", "main"))
    assert reported(repo) == ""  # the base went backwards: recorded, not reported


def test_after_rebase_picks_the_newest_of_origin_main_and_spec(repo: Path) -> None:
    on_feature(repo)
    git(repo, "update-ref", "refs/remotes/origin/spec/x", "main")
    reported(repo)
    advance_base(repo, "AGENTS.md")
    git(repo, "update-ref", "refs/remotes/origin/spec/x", "main")
    git(repo, "rebase", "-q", "main")
    assert "AGENTS.md" in reported(repo)


def load_after_rebase() -> ModuleType:
    spec = importlib.util.spec_from_file_location("after_rebase_under_test", HOOKS / "after_rebase.py")
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_after_rebase_git_failure_in_diff_leaves_state_for_a_retry(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    mod = load_after_rebase()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path_factory.mktemp("state")))
    on_feature(repo)
    data = call(repo)
    assert mod.check(data) is None
    advance_base(repo, "AGENTS.md")
    git(repo, "rebase", "-q", "main")
    real = mod.git
    monkeypatch.setattr(mod, "git", lambda cwd, *a: None if a[:1] == ("diff",) else real(cwd, *a))
    assert mod.check(data) is None
    monkeypatch.setattr(mod, "git", real)
    assert "AGENTS.md" in (mod.check(data) or "")


def dated_commit(repo: Path, name: str, when: str) -> None:
    (repo / name).write_text("new\n")
    git(repo, "add", name)
    env = {**GIT_ENV, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when}
    subprocess.run(["git", "commit", "-q", "-m", name], cwd=repo, env=env, check=True)  # noqa: S603, S607


def test_after_rebase_spec_base_ahead_of_origin_main_is_the_base(repo: Path) -> None:
    on_feature(repo)
    git(repo, "update-ref", "refs/remotes/origin/spec/x", "main")
    reported(repo)
    git(repo, "switch", "-q", "-c", "specb", "main")
    dated_commit(repo, "AGENTS.md", "2031-01-01T00:00:00Z")
    git(repo, "update-ref", "refs/remotes/origin/spec/x", "specb")
    git(repo, "switch", "-q", "feature")
    git(repo, "rebase", "-q", "specb")  # origin/main stays at the fork point
    assert "AGENTS.md" in reported(repo)


def test_after_rebase_unordered_bases_pick_the_newest_by_date(repo: Path) -> None:
    on_feature(repo)
    git(repo, "update-ref", "refs/remotes/origin/spec/x", "main")
    reported(repo)
    git(repo, "switch", "-q", "-c", "m1", "main")
    dated_commit(repo, "m.py", "2030-01-01T00:00:00Z")
    git(repo, "switch", "-q", "-c", "s1", "main")
    dated_commit(repo, "CLAUDE.md", "2031-01-01T00:00:00Z")
    git(repo, "update-ref", "refs/remotes/origin/main", "m1")
    git(repo, "update-ref", "refs/remotes/origin/spec/x", "s1")
    git(repo, "switch", "-q", "feature")
    git(repo, "merge", "-q", "--no-edit", "m1", "s1")
    assert "CLAUDE.md" in reported(repo)


def test_after_rebase_garbage_state_is_a_base_switch(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = load_after_rebase()
    monkeypatch.setattr(tempfile, "tempdir", os.environ["TMPDIR"])
    on_feature(repo)
    reported(repo)
    top = git(repo, "rev-parse", "--show-toplevel")
    state = mod._state_file(top, "feature")  # noqa: SLF001 -- the hook's own key function
    state.write_text("not-a-sha")
    assert reported(repo) == ""
    assert state.read_text() == git(repo, "rev-parse", "main")
    advance_base(repo, "AGENTS.md")
    git(repo, "rebase", "-q", "main")
    assert "AGENTS.md" in reported(repo)


@pytest.mark.parametrize(
    "path", ["Makefile", ".pre-commit-config.yaml", "deploy/commit-paths.sh", "deploy/review-record.py"]
)
def test_after_rebase_more_process_paths(repo: Path, path: str) -> None:
    on_feature(repo)
    reported(repo)
    advance_base(repo, path)
    git(repo, "rebase", "-q", "main")
    assert path in reported(repo)


def test_after_rebase_cli_lists_paths(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, "deploy/gh/pr-state.sh")
    commit(repo, "src/a.py")
    p = run("after_rebase.py", "--old", base, "--new", "HEAD", cwd=repo)
    assert p.returncode == 0
    assert p.stdout.split() == ["deploy/gh/pr-state.sh"]


# form_check

FIELD = r"^score: .*$"
PRISTINE = "title\nscore: \nnote\nscore: \n"


def form_files(tmp_path: Path, filled: str, pristine: str = PRISTINE) -> tuple[Path, Path]:
    f, p = tmp_path / "form.txt", tmp_path / "pristine.txt"
    f.write_bytes(filled.encode())
    p.write_bytes(pristine.encode())
    return f, p


def check(f: Path, p: Path) -> subprocess.CompletedProcess[str]:
    return run("form_check.py", "check", str(f), str(p), "--field", FIELD)


def test_check_ok_when_only_fields_changed(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: high\n")
    r = check(f, p)
    assert (r.returncode, r.stdout.strip()) == (0, "ok")


def test_check_reports_changed_line_without_text(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nSECRETNOTE\nscore: 1\n")
    r = check(f, p)
    assert r.returncode == 1
    assert "line 3 changed" in r.stdout
    assert "SECRETNOTE" not in r.stdout + r.stderr


def test_check_reports_moved_field(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nnote\nscore: 3\nscore: 1\n")
    r = check(f, p)
    assert "line 2 field-moved" in r.stdout or "line 2 changed" in r.stdout
    assert r.returncode == 1
    f, p = form_files(tmp_path, "title\nscore: 3\nscore: x\nscore: 1\n")
    assert "line 3 changed" in check(f, p).stdout  # a field line where a plain one was


def test_check_field_line_replaced_by_plain_text(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nverdict 3\nnote\nscore: 1\n")
    assert "line 2 field-moved" in check(f, p).stdout


def test_check_line_count(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\nextra\n")
    r = check(f, p)
    assert r.returncode == 1
    assert "count" in r.stdout


def test_check_crlf_and_missing_trailing_newline(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\r\nscore: 3\r\nnote\r\nscore: 1\r\n", "title\r\nscore: \nnote\r\nscore: \r\n")
    assert check(f, p).returncode == 0  # same style, same final newline


@pytest.mark.parametrize(
    "filled",
    [
        "title\r\nscore: 3\r\nnote\r\nscore: 1\r\n",
        "title\nscore: 3\nnote\nscore: 1",
        "title\nscore: 3\nnote\nscore: 1\n\n",
    ],
)
def test_check_eol_changes_are_a_problem(tmp_path: Path, filled: str) -> None:
    f, p = form_files(tmp_path, filled)
    r = check(f, p)
    assert r.returncode == 1
    assert "eol" in r.stdout or "count" in r.stdout


def test_check_lists_at_most_20(tmp_path: Path) -> None:
    pristine = "".join(f"l{i}\n" for i in range(30))
    f, p = form_files(tmp_path, "".join(f"m{i}\n" for i in range(30)), pristine)
    r = check(f, p)
    assert r.stdout.count("changed") == 20
    assert "+11 more" in r.stdout  # 30 changed lines and the missing field line


def brief(f: Path, p: Path, extra: str = "") -> str:
    return f"Fill the form.\nForm file: {f}\nForm pristine: {p}\nForm field: {FIELD}\n{extra}Done.\n"


def fake_transcript(tmp_path: Path, prompt: str) -> Path:
    t = tmp_path / "agent.jsonl"
    entries = [
        {"type": "system", "message": {"role": "system", "content": "x"}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}},
        {"type": "user", "message": {"role": "user", "content": "second"}},
    ]
    t.write_text("\n".join(json.dumps(e) for e in entries) + "\n")
    return t


def stop_call(tmp_path: Path, prompt: str, report: str = "done", active: bool = False) -> dict:
    return {
        "hook_event_name": "SubagentStop",
        "agent_type": "form-filler",
        "agent_transcript_path": str(fake_transcript(tmp_path, prompt)),
        "last_assistant_message": report,
        "stop_hook_active": active,
        "session_id": "s1",
        "agent_id": "a1",
        "cwd": str(tmp_path),
    }


def test_subagent_stop_blocks_broken_form(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    r = run("form_check.py", "subagent-stop", data=stop_call(tmp_path, brief(f, p)))
    out = json.loads(r.stdout)
    assert out["decision"] == "block"
    assert "line 3 changed" in out["reason"]
    assert "CHANGED" not in r.stdout


def test_subagent_stop_ok_and_active_and_no_form(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    assert run("form_check.py", "subagent-stop", data=stop_call(tmp_path, brief(f, p))).stdout == ""
    call = stop_call(tmp_path, "just do things")
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""


def test_subagent_stop_blocks_quoted_text(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    (tmp_path / "notes.json").write_text(json.dumps({"t": "the quick brown fox jumps over"}))
    prompt = brief(f, p, f"Text-free: {tmp_path}/notes.json\n")
    call = stop_call(tmp_path, prompt, report="He wrote: The quick brown fox, honestly jumps.")
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""  # only 4 words in a row
    call = stop_call(tmp_path, prompt, report="The quick brown fox jumps over lazy dogs")
    out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
    assert "quotes 2 word sequences" in out["reason"]
    assert "quick" not in out["reason"]


def agent_call(tmp_path: Path, prompt: str, response: object, background: bool = False) -> dict:
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "Agent",
        "tool_input": {"prompt": prompt, "run_in_background": background},
        "tool_response": response,
        "cwd": str(tmp_path),
    }


def context(r: subprocess.CompletedProcess[str]) -> str:
    return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]


def test_post_agent_ok_and_failed(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    r = run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), "done"))
    assert context(r) == f"form check ok: {f}"
    f.write_text("title\nscore: 3\nREWRITTEN\nscore: 1\n")
    r = run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), "done"))
    assert "form check FAILED" in context(r)
    assert "line 3 changed" in context(r)
    assert "REWRITTEN" not in r.stdout


def test_post_agent_background_reminder(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    r = run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), "", True))
    assert "form_check.py check" in context(r)
    assert "notification" in context(r)


def test_post_agent_without_form_lines_is_silent(tmp_path: Path) -> None:
    r = run("form_check.py", "post-agent", data=agent_call(tmp_path, "plain brief", "ok"))
    assert (r.returncode, r.stdout) == (0, "")


@pytest.mark.parametrize(
    "response",
    [
        "The quick brown fox jumps over",
        {"content": [{"type": "text", "text": "the quick brown fox jumps over"}]},
        [{"type": "text", "text": "THE QUICK BROWN FOX JUMPS OVER"}],
    ],
)
def test_post_agent_text_free_counts_without_echo(tmp_path: Path, response: object) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    (tmp_path / "t.jsonl").write_text(json.dumps({"text": "The quick brown fox jumps over."}) + "\nplain line\n")
    prompt = brief(f, p, f"Text-free: {tmp_path}/*.jsonl\n")
    r = run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, response))
    assert "quotes 2 word sequences" in context(r)
    assert "quick" not in context(r).lower()


def test_text_free_cli_zero_and_count(tmp_path: Path) -> None:
    (tmp_path / "t.txt").write_text("alpha beta gamma delta epsilon zeta\n")
    base = ("text-free", "--glob", "t.txt")
    hit = run("form_check.py", *base, data="alpha beta gamma delta epsilon", cwd=tmp_path)
    miss = run("form_check.py", *base, data="alpha beta gamma delta", cwd=tmp_path)
    assert (hit.stdout.strip(), miss.stdout.strip()) == ("1", "0")


@pytest.mark.parametrize("mode", ["subagent-stop", "post-agent"])
def test_form_check_garbage_is_silent(mode: str) -> None:
    r = run("form_check.py", mode, data="{{ not json")
    assert (r.returncode, r.stdout) == (0, "")


# settings


def test_settings_wires_existing_scripts() -> None:
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text())
    assert set(settings) == {"hooks"}
    commands = [h["command"] for groups in settings["hooks"].values() for g in groups for h in g["hooks"]]
    assert len(commands) == 4
    for cmd in commands:
        m = re.search(r'"\$CLAUDE_PROJECT_DIR"(/\S+\.py)', cmd)
        assert m, cmd
        assert (ROOT / m.group(1).lstrip("/")).is_file()
    assert settings["hooks"]["SubagentStop"][0]["matcher"] == "*"  # every agent type: text-free briefs too
    assert (ROOT / ".claude" / "agents" / "form-filler.md").is_file()


# fail-loud and confinement


def test_post_agent_invalid_regex_says_did_not_run(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "a\n")
    prompt = f"Form file: {f}\nForm pristine: {p}\nForm field: (unclosed\n"
    r = run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "done"))
    assert "form check DID NOT RUN" in context(r)
    assert "form_check.py check" in context(r)


def test_post_agent_long_pattern_and_missing_file(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "a\n")
    prompt = f"Form file: {f}\nForm pristine: {p}\nForm field: {'a' * 201}\n"
    assert "over 200" in context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "")))
    prompt = f"Form file: {tmp_path}/nope\nForm pristine: {p}\nForm field: x\n"
    r = run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, ""))
    assert "form check DID NOT RUN" in context(r)  # never a reject: the hook cannot tell the agent's fault
    assert "does not exist" in context(r)
    assert "FAILED" not in context(r)
    r = run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", background=True))
    assert "DID NOT RUN" in context(r)  # at launch it is a brief fault
    assert "fix the brief and relaunch" in context(r)


def test_subagent_stop_did_not_run_does_not_block(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "a\n")
    prompt = f"Form file: {f}\nForm pristine: {p}\nForm field: (unclosed\n"
    for active in (False, True):
        call = stop_call(tmp_path, prompt, active=active)
        r = run("form_check.py", "subagent-stop", data=call)
        out = json.loads(r.stdout)
        assert (r.returncode, "decision" in out) == (0, False)
        assert out["systemMessage"].startswith("form check DID NOT RUN: form brief INVALID: ")


def test_paths_outside_project_root_do_not_run(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("a\n")
    inside = root / "in.txt"
    inside.write_text("a\n")
    for prompt in (
        f"Form file: {outside}\nForm pristine: {inside}\nForm field: a\n",
        f"Form file: {inside}\nForm pristine: ../outside.txt\nForm field: a\n",
        f"Form file: {inside}\nForm pristine: {inside}\nForm field: a\nText-free: ../*.txt\n",
    ):
        r = run("form_check.py", "post-agent", data=agent_call(root, prompt, "done", background=True))
        assert "DID NOT RUN" in context(r)
        assert "outside the project root" in context(r)


def test_project_dir_env_sets_the_root(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "a\n", "x\n")
    prompt = f"Form file: {f}\nForm pristine: {p}\nForm field: x\n"
    other = tmp_path / "elsewhere"
    other.mkdir()
    call = agent_call(other, prompt, "done")
    assert "DID NOT RUN" in context(run("form_check.py", "post-agent", data=call))
    ok = run("form_check.py", "post-agent", data=call, env={"CLAUDE_PROJECT_DIR": str(tmp_path)})
    assert "form check FAILED" in context(ok)  # inside the root now: checked, and the line changed


def _load_form_check():  # noqa: ANN202 -- a module object
    spec = importlib.util.spec_from_file_location("form_check_under_test", HOOKS / "form_check.py")
    assert spec is not None
    assert spec.loader is not None
    form_check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(form_check)
    return form_check


def test_text_free_over_the_word_sequence_cap_does_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    form_check = _load_form_check()
    (tmp_path / "a.txt").write_text("one two three four five six seven\n")
    (tmp_path / "b.txt").write_text("red green blue cyan pink gold\n")
    monkeypatch.setattr(form_check, "MAX_GRAMS", 3)
    with pytest.raises(form_check.NotRun, match="more than 3 word sequences"):  # b.txt would be skipped
        form_check.text_free_count(["*.txt"], "red green blue cyan pink", tmp_path)
    monkeypatch.setattr(form_check, "MAX_GRAMS", 5)  # exactly at the cap: everything was read
    assert form_check.text_free_count(["*.txt"], "red green blue cyan pink", tmp_path) == 1


def test_text_free_over_the_file_size_cap_does_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    form_check = _load_form_check()
    (tmp_path / "a.txt").write_text("one two three four five six seven\n")
    monkeypatch.setattr(form_check, "MAX_FILE_BYTES", 10)  # the quoted words lie past the first 10 bytes
    with pytest.raises(form_check.NotRun, match="a.txt is larger than 10 bytes"):
        form_check.text_free_count(["*.txt"], "three four five six seven", tmp_path)


@pytest.mark.parametrize("bad", ["-x", "--output=/tmp/x", "nosuchref"])
def test_after_rebase_cli_rejects_bad_refs(repo: Path, bad: str) -> None:
    p = run("after_rebase.py", "--old", bad, "--new", "HEAD", cwd=repo)
    assert p.returncode == 2
    assert p.stdout == ""


def test_subagent_stop_rechecks_with_stop_hook_active_up_to_three_tries(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p), active=True)
    reasons = [json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"] for _ in range(3)]
    assert [f"try {n} of 3" in r for n, r in enumerate(reasons, start=1)] == [True] * 3
    assert "last try" in reasons[2]
    assert "last try" not in reasons[1]
    for _ in range(2):  # cap reached: allowed to stop (no block), and resuming does not restart at try 1
        out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
        assert "decision" not in out
        assert "retries used up" in out["systemMessage"]
    f.write_text("title\nscore: 3\nnote\nscore: 1\n")  # a clean check ends the counter
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""
    f.write_text("title\nscore: 3\nCHANGED\nscore: 1\n")
    assert "try 1 of 3" in json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"]


def test_subagent_stop_fixed_file_passes_and_resets_counter(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p), active=True)
    assert "try 1 of 3" in json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"]
    f.write_text("title\nscore: 3\nnote\nscore: 1\n")
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""
    f.write_text("title\nscore: 3\nCHANGED\nscore: 1\n")
    assert "try 1 of 3" in json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"]


def test_check_commands_are_shell_quoted(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "a\n", "it's x\n")
    prompt = f"Form file: {f}\nForm pristine: {p}\nForm field: it's [x]\n"
    bg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
    assert "--field 'it'\"'\"'s [x]'" in bg
    bad = prompt.replace("[x]", "(")
    nr = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, bad, "")))
    assert "--field 'it'\"'\"'s ('" in nr


@pytest.mark.parametrize("target", ["HEAD", "HEAD~1", "@", "HEAD^"])
def test_review_target_denies_symbolic_commit_targets(repo: Path, target: str) -> None:
    commit(repo, "second.txt")
    p = run("review_target.py", data=skill_call(repo, f"low {target}"))
    assert json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_review_target_denies_uppercase_and_parent_sha(repo: Path) -> None:
    sha = git(repo, "rev-parse", "HEAD")
    # an all-digit short sha reads as a PR number, by design, so only letter-bearing ones are probed
    short = [t for t in (sha[:8].upper(), f"{sha[:8]}^{{commit}}") if not t.isdigit()]
    for target in (sha.upper(), *short):
        p = run("review_target.py", data=skill_call(repo, target))
        assert "deny" in p.stdout, target


def test_review_target_allows_existing_path_and_digits(repo: Path) -> None:
    commit(repo, "HEADER.md")
    git(repo, "branch", "feature-x")
    for args in ("HEADER.md", "123", "feature-x", "high feature-x HEADER.md"):
        assert run("review_target.py", data=skill_call(repo, args)).stdout == "", args


def test_subagent_stop_counter_does_not_follow_a_planted_link(tmp_path: Path) -> None:
    # Security review (round 6): the counter lives in a private 0700 folder and is written without following links.
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    folder = Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}"
    folder.mkdir(mode=0o700)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep\n")
    (folder / hashlib.sha256(b"s1|a1").hexdigest()[:16]).symlink_to(victim)
    run("form_check.py", "subagent-stop", data=stop_call(tmp_path, brief(f, p)))
    assert victim.read_text() == "keep\n"


def test_subagent_stop_tightens_a_loose_counter_folder(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    folder = Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}"
    folder.mkdir()
    folder.chmod(0o777)
    out = run("form_check.py", "subagent-stop", data=stop_call(tmp_path, brief(f, p)))
    assert json.loads(out.stdout)["decision"] == "block"
    assert folder.stat().st_mode & 0o777 == 0o700
    assert len(list(folder.iterdir())) == 1


def test_subagent_stop_refuses_a_linked_counter_folder(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    target = tmp_path_factory.mktemp("elsewhere")
    (Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}").symlink_to(target)
    r = run("form_check.py", "subagent-stop", data=stop_call(tmp_path, brief(f, p)))
    assert (r.returncode, r.stdout) == (0, "")
    assert "refusing the counter folder" in r.stderr
    assert list(target.iterdir()) == []


@pytest.mark.parametrize(
    "response",
    [
        "Async agent launched successfully. It is running in the background.",
        {"status": "async_launched"},
        {"content": [{"type": "text", "text": "Agent is running in the background"}]},
    ],
)
def test_post_agent_launch_acknowledgement_is_armed_not_ok(tmp_path: Path, response: object) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")  # filled, yet the response says launch
    r = run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), response))
    msg = context(r)
    assert msg.startswith(f"form check armed for {f}: when the agent's notification arrives, run ")
    assert "form_check.py check" in msg
    assert "form check ok" not in msg


def test_post_agent_untouched_form_without_ack_says_unchanged(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, PRISTINE)
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), "")))
    assert msg.startswith(f"form {f} unchanged: if the agent is still running, run ")
    assert "filled nothing: reject its work" in msg
    assert "armed" not in msg


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ("Form field: (unclosed\n", "not a valid regex"),
        (f"Form field: {'a' * 201}\n", "over 200"),
    ],
)
def test_post_agent_launch_validates_brief(tmp_path: Path, extra: str, reason: str) -> None:
    f, p = form_files(tmp_path, PRISTINE)
    prompt = f"Form file: {f}\nForm pristine: {p}\n{extra}"
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
    assert msg.startswith("form check DID NOT RUN: form brief INVALID")
    assert reason in msg
    assert msg.endswith("fix the brief and relaunch")


def test_post_agent_launch_missing_file_is_invalid(tmp_path: Path) -> None:
    _, p = form_files(tmp_path, PRISTINE)
    prompt = f"Form file: {tmp_path}/missing.txt\nForm pristine: {p}\nForm field: x\n"
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
    assert "form brief INVALID" in msg
    assert "does not exist" in msg


def test_worktrees_of_the_same_repository_are_allowed(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    wt = tmp_path_factory.mktemp("wt") / "tree"
    git(repo, "worktree", "add", "-q", "-b", "side", str(wt))
    f, p = form_files(wt, "title\nscore: 3\nnote\nscore: 1\n")
    call = agent_call(wt, brief(f, p), "done")
    r = run("form_check.py", "post-agent", data=call, env={"CLAUDE_PROJECT_DIR": str(repo)})
    assert context(r) == f"form check ok: {f}"
    other = tmp_path_factory.mktemp("stranger")
    g, q = form_files(other, "title\nscore: 3\nnote\nscore: 1\n")
    r = run(
        "form_check.py",
        "post-agent",
        data=agent_call(other, brief(g, q), "done"),
        env={"CLAUDE_PROJECT_DIR": str(repo)},
    )
    assert "DID NOT RUN" in context(r)


def test_review_target_denies_head_even_with_origin_head(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    clone = tmp_path_factory.mktemp("clone") / "c"
    git(repo, "clone", "-q", str(repo), str(clone))
    assert "origin/HEAD" in git(clone, "branch", "-r")
    p = run("review_target.py", data=skill_call(clone, "low HEAD"))
    assert "deny" in p.stdout
    assert run("review_target.py", data=skill_call(clone, "low main")).stdout == ""


def text_only_brief(tmp_path: Path) -> str:
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")
    return f"Summarise.\nText-free: {tmp_path}/t.txt\n"


def test_subagent_stop_text_free_only_brief_blocks_up_to_three_tries(tmp_path: Path) -> None:
    call = stop_call(tmp_path, text_only_brief(tmp_path), report="the quick brown fox jumps over", active=True)
    reasons = [json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"] for _ in range(3)]
    assert all("quotes" in r for r in reasons)
    assert "try 3 of 3" in reasons[2]
    assert "retries used up" in json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["systemMessage"]
    clean = stop_call(tmp_path, text_only_brief(tmp_path), report="a summary in other words")
    assert run("form_check.py", "subagent-stop", data=clean).stdout == ""


def test_post_agent_text_free_only_brief(tmp_path: Path) -> None:
    prompt = text_only_brief(tmp_path)
    bad = run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "the quick brown fox jumps over"))
    assert "text-free check FAILED" in context(bad)
    assert run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "fine")).stdout == ""
    assert "text-free check armed" in context(
        run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True))
    )


def test_counter_key_falls_back_to_transcript_path(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    one = stop_call(tmp_path, brief(f, p))
    del one["agent_id"]
    run("form_check.py", "subagent-stop", data=one)
    other = tmp_path / "other"
    other.mkdir()
    two = stop_call(other, brief(f, p))
    del two["agent_id"]
    two["cwd"] = str(tmp_path)
    reason = json.loads(run("form_check.py", "subagent-stop", data=two).stdout)["reason"]
    assert "try 1 of 3" in reason  # a different transcript is a different agent


def test_placeholder_lines_are_ignored(tmp_path: Path) -> None:
    prompt = (
        "Form file: <path>\nForm pristine: <path>\n"
        "Form field: <regex of the lines whose values are yours to fill>\n"
        "Text-free: <glob of files whose text must not appear in your report>\n"
    )
    assert run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "x")).stdout == ""
    call = stop_call(tmp_path, prompt)
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""


def test_check_unfilled_form_is_a_problem(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, PRISTINE)
    r = check(f, p)
    assert r.returncode == 1
    assert "no field filled" in r.stdout
    out = json.loads(run("form_check.py", "subagent-stop", data=stop_call(tmp_path, brief(f, p))).stdout)
    assert out["decision"] == "block"
    assert "no field filled" in out["reason"]
    assert "fill every" not in out["reason"]


def test_check_with_no_matching_field_line_is_a_problem(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "a\nb\n", "a\nb\n")
    r = run("form_check.py", "check", str(f), str(p), "--field", "^zzz$")
    assert (r.returncode, r.stdout.strip()) == (1, "no field line matched")


def test_launch_validation_covers_every_brief(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, PRISTINE)
    form = "form check DID NOT RUN: form brief INVALID: "
    free = "text-free check DID NOT RUN: "
    cases = {
        f"Form file: {f}\n": (form, "Form pristine missing"),
        f"Form pristine: {p}\n": (form, "Form file missing"),
        "Text-free: nothing/here*.txt\n": (free, "matches no file"),
        "Text-free: ../*.md\n": (free, "matches no file"),
    }
    for prompt, (prefix, reason) in cases.items():
        msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
        assert msg.startswith(prefix), prompt
        assert reason in msg


def test_launch_validation_text_free_glob_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("x\n")
    prompt = f"Text-free: {tmp_path}/secret.txt\n"
    msg = context(run("form_check.py", "post-agent", data=agent_call(root, prompt, "", True)))
    assert msg.startswith("text-free check DID NOT RUN: a path is outside the project root")


def test_launch_ack_only_counts_in_status_or_first_line(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    report = "Filled both fields.\nThe service is running in the background of my notes."
    assert (
        context(run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), report)))
        == f"form check ok: {f}"
    )


def test_unchanged_branch_still_counts_quoted_text(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, PRISTINE)
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")
    prompt = brief(f, p, f"Text-free: {tmp_path}/t.txt\n")
    msg = context(
        run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "the quick brown fox jumps over"))
    )
    assert "unchanged" in msg
    assert "quotes 2 word sequences" in msg
    assert "quick" not in msg


def test_partly_filled_form_passes(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: \n")
    assert check(f, p).returncode == 0


def test_only_the_template_values_are_placeholders(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, PRISTINE, "<td>x\n<score>\n")
    template = "<regex of the lines whose values are yours to fill>"
    prompt = f"Form file: {f}\nForm pristine: {p}\nForm field: ^<td>\nForm field: <score>\nForm field: {template}\n"
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
    assert "armed" in msg
    assert "'^<td>'" in msg
    assert "'<score>'" in msg
    assert "regex of the lines" not in msg


def test_type_keys_are_skipped_in_the_response_but_not_in_protected_files(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    (tmp_path / "t.json").write_text(json.dumps({"type": "alpha beta gamma delta epsilon"}))
    prompt = brief(f, p, f"Text-free: {tmp_path}/t.json\n")
    quoted = [{"type": "text", "text": "ok"}, {"text": "x", "type": "alpha beta gamma delta epsilon"}]
    assert "FAILED" not in context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, quoted)))
    report = {"content": [{"type": "text", "text": "alpha beta gamma delta epsilon"}]}
    assert "quotes 1 word" in context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, report)))


def test_brief_addendum_placeholders_match_the_hook() -> None:
    text = (ROOT / ".claude" / "skills" / "openspec-apply-change" / "brief.md").read_text()
    section = text.split("## Form-filler addendum", 1)[1]
    block = section.split("```text\n", 1)[1].split("```", 1)[0]
    values = {
        m.group(1)
        for line in block.splitlines()
        if (m := re.match(r"(?:Form file|Form pristine|Form field|Text-free):\s*(<.*>)\s*$", line))
    }
    sys.path.insert(0, str(HOOKS))
    try:
        spec = importlib.util.spec_from_file_location("form_check_ph", HOOKS / "form_check.py")
        assert spec is not None
        assert spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(HOOKS))
    assert values == set(mod.PLACEHOLDERS)


def test_after_rebase_sub_agent_keeps_the_base_it_was_seeded_with(repo: Path) -> None:
    on_feature(repo)
    reported(repo)  # main state: A
    assert reported(repo, agent_id="sub1") == ""  # seeds A into the agent's own file
    advance_base(repo, "AGENTS.md")
    git(repo, "rebase", "-q", "main")
    assert "AGENTS.md" in reported(repo)  # the main session reports and stores B
    assert "AGENTS.md" in reported(repo, agent_id="sub1")  # the agent still compares against A


def test_after_rebase_ignores_state_files_not_owned_by_us(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    mod = load_after_rebase()
    state = tmp_path_factory.mktemp("st") / "s"
    state.write_text("abc123")
    assert mod._seen(state) == "abc123"  # noqa: SLF001 -- the hook's own reader
    monkeypatch.setattr(os, "getuid", lambda: os.stat(state).st_uid + 1)
    assert mod._seen(state) == ""  # noqa: SLF001


def test_after_rebase_prunes_state_files_older_than_30_days(repo: Path) -> None:
    folder = Path(os.environ["TMPDIR"]) / f"after_rebase_{os.getuid()}"
    folder.mkdir(mode=0o700)
    old, fresh = folder / "old", folder / "fresh"
    old.write_text("x")
    fresh.write_text("x")
    long_ago = time.time() - 31 * 24 * 3600
    os.utime(old, (long_ago, long_ago))
    on_feature(repo)
    reported(repo)
    assert not old.exists()
    assert fresh.exists()


@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired("git", 1), FileNotFoundError("git")])
def test_after_rebase_cli_git_that_cannot_run_exits_2(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], exc: Exception
) -> None:
    mod = load_after_rebase()

    def boom(*_a: object, **_k: object) -> None:
        raise exc

    monkeypatch.setattr(mod.subprocess, "run", boom)
    monkeypatch.setattr(sys, "argv", ["after_rebase.py", "--old", "HEAD", "--new", "HEAD"])
    with pytest.raises(SystemExit) as raised:
        mod.main()
    assert raised.value.code == 2
    assert "could not run" in capsys.readouterr().err


def test_launch_refuses_a_field_regex_that_matches_no_pristine_line(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, PRISTINE)
    for fields, reason in (("Form field: nomatch\n", "matches no pristine line"), ("", "no Form field line")):
        prompt = f"Form file: {f}\nForm pristine: {p}\n{fields}"
        msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
        assert msg.startswith("form check DID NOT RUN: form brief INVALID")
        assert reason in msg


def test_text_free_quote_across_a_wrap_in_plain_text_is_counted(tmp_path: Path) -> None:
    (tmp_path / "t.txt").write_text("the quick brown\nfox jumps over\nthe lazy dog\n")
    r = run("form_check.py", "text-free", "--glob", "t.txt", data="the quick brown fox jumps over", cwd=tmp_path)
    assert r.stdout.strip() == "2"


def test_text_free_plain_text_with_one_json_looking_line_is_still_plain(tmp_path: Path) -> None:
    (tmp_path / "t.txt").write_text('alpha beta gamma\n"delta epsilon zeta"\n')
    r = run("form_check.py", "text-free", "--glob", "t.txt", data="beta gamma delta epsilon zeta", cwd=tmp_path)
    assert r.stdout.strip() == "1"  # not all lines are JSON, so the whole file is one text


def test_after_rebase_a_read_state_survives_the_prune(repo: Path) -> None:
    on_feature(repo)
    reported(repo)
    folder = Path(os.environ["TMPDIR"]) / f"after_rebase_{os.getuid()}"
    (state,) = list(folder.iterdir())
    long_ago = time.time() - 40 * 24 * 3600
    os.utime(state, (long_ago, long_ago))
    advance_base(repo, "AGENTS.md")
    git(repo, "rebase", "-q", "main")
    assert "AGENTS.md" in reported(repo)  # the old state was read (and kept), not pruned first
    assert state.exists()
    assert time.time() - state.stat().st_mtime < 3600


def test_subagent_stop_skips_transcript_lines_that_are_not_objects(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    transcript = Path(call["agent_transcript_path"])
    transcript.write_text('[1, 2]\n42\n"text"\nnull\n' + transcript.read_text())
    r = run("form_check.py", "subagent-stop", data=call)
    assert json.loads(r.stdout)["decision"] == "block"


def test_text_free_globs_include_dotfiles(tmp_path: Path) -> None:
    (tmp_path / ".hidden.txt").write_text("the quick brown fox jumps over\n")
    r = run("form_check.py", "text-free", "--glob", "*.txt", data="the quick brown fox jumps over", cwd=tmp_path)
    assert r.stdout.strip() == "2"
    f, p = form_files(tmp_path, PRISTINE)
    prompt = f"Form file: {f}\nForm pristine: {p}\nForm field: score\nText-free: {tmp_path}/.hidden*\n"
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
    assert "armed" in msg


def test_check_cli_with_a_bad_regex_exits_2(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, PRISTINE)
    r = run("form_check.py", "check", str(f), str(p), "--field", "(unclosed")
    assert r.returncode == 2
    assert "could not run" in r.stdout
    r = run("form_check.py", "check", str(f), str(p), "--field", "a" * 201)
    assert r.returncode == 2


def test_after_rebase_lists_non_ascii_process_paths(repo: Path) -> None:
    on_feature(repo)
    reported(repo)
    advance_base(repo, ".claude/skills/caf\u00e9/SKILL.md")
    git(repo, "rebase", "-q", "main")
    assert ".claude/skills/caf\u00e9/SKILL.md" in reported(repo)


def test_subagent_stop_finds_the_brief_in_a_later_user_message(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    transcript = Path(call["agent_transcript_path"])
    early = json.dumps({"type": "user", "message": {"role": "user", "content": "no form lines here"}})
    transcript.write_text(early + "\n" + transcript.read_text())
    assert json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["decision"] == "block"


def isolated_call(tmp_path: Path, prompt: str, isolation: str, response: object = "done") -> dict:
    call = agent_call(tmp_path, prompt, response)
    call["tool_input"]["isolation"] = isolation
    return call


def test_post_agent_isolated_files_are_not_compared_here(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    for prompt in (
        f"Form file: form.txt\nForm pristine: pristine.txt\nForm field: {FIELD}\n",
        brief(f, p),  # absolute paths too
    ):
        msg = context(run("form_check.py", "post-agent", data=isolated_call(tmp_path, prompt, "worktree")))
        assert msg.startswith("form check could not run here")
        assert "form_check.py check" in msg
        assert "FAILED" not in msg


def test_post_agent_isolated_remote_runs_on_the_pushed_branch(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, PRISTINE)
    msg = context(run("form_check.py", "post-agent", data=isolated_call(tmp_path, brief(f, p), "remote")))
    assert msg.startswith("form check must run on the agent's pushed branch")


def test_post_agent_isolated_bad_regex_is_invalid(tmp_path: Path) -> None:
    prompt = "Form file: a.txt\nForm pristine: b.txt\nForm field: (unclosed\n"
    msg = context(run("form_check.py", "post-agent", data=isolated_call(tmp_path, prompt, "worktree")))
    assert msg.startswith("form check DID NOT RUN: form brief INVALID")
    assert "not a valid regex" in msg


def test_post_agent_isolated_foreground_still_counts_quoted_text(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, PRISTINE)
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")
    prompt = brief(f, p, f"Text-free: {tmp_path}/t.txt\n")
    call = isolated_call(tmp_path, prompt, "worktree", "the quick brown fox jumps over")
    assert "quotes 2 word sequences" in context(run("form_check.py", "post-agent", data=call))


def test_subagent_stop_a_later_form_message_replaces_the_whole_form_and_meta_is_skipped(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    other = tmp_path / "other.txt"
    other.write_text("title\nscore: 3\nnote\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))  # the first message names a broken form
    transcript = Path(call["agent_transcript_path"])
    extra = [
        {"type": "user", "message": {"role": "user", "content": brief(other, p)}},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": brief(f, p)}},
    ]
    transcript.write_text(transcript.read_text() + "".join(json.dumps(e) + "\n" for e in extra))
    # the last real brief names a form that is fine, so nothing blocks
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""


def test_post_agent_isolated_out_of_project_text_free_glob_did_not_run(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("x\n")
    f, p = root / "f.txt", root / "p.txt"
    f.write_text(PRISTINE)
    p.write_text(PRISTINE)
    prompt = brief(f, p, f"Text-free: {tmp_path}/secret.txt\n")
    for response in ("done", "Async agent launched"):
        call = isolated_call(root, prompt, "worktree", response)
        msg = context(run("form_check.py", "post-agent", data=call))
        assert "text-free check DID NOT RUN: a path is outside the project root" in msg


def test_brief_continuation_with_only_text_free_keeps_the_form(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")
    call = stop_call(tmp_path, brief(f, p), report="the quick brown fox jumps over")
    transcript = Path(call["agent_transcript_path"])
    text = f"Also:\nText-free: {tmp_path}/t.txt\n"
    more = {"type": "user", "message": {"role": "user", "content": text}}
    transcript.write_text(transcript.read_text() + json.dumps(more) + "\n")
    reason = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"]
    assert "line 3 changed" in reason  # the structural check is still on
    assert "quotes 2 word sequences" in reason  # and the continuation's Text-free applies


def follow_up(call: dict, text: str) -> None:
    transcript = Path(call["agent_transcript_path"])
    more = {"type": "user", "message": {"role": "user", "content": text}}
    transcript.write_text(transcript.read_text() + json.dumps(more) + "\n")


def test_brief_follow_up_with_all_three_form_lines_replaces_the_form(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    good = tmp_path / "good.txt"
    good.write_text("title\nscore: 3\nnote\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    follow_up(call, brief(good, p))
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        ("Form file: {good}\n", "Form pristine missing"),
        ("Form file: {good}\nForm pristine: {p}\n", "no Form field line"),
        ("Form pristine: {p}\nForm field: score\n", "Form file missing"),
    ],
)
def test_brief_incomplete_follow_up_is_invalid_and_does_not_block(tmp_path: Path, lines: str, reason: str) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    good = tmp_path / "good.txt"
    good.write_text("title\nscore: 3\nnote\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    follow_up(call, lines.format(good=good, p=p))
    r = run("form_check.py", "subagent-stop", data=call)
    out = json.loads(r.stdout)
    assert "decision" not in out
    assert out["systemMessage"] == f"form check DID NOT RUN: form brief INVALID: {reason}"
    assert list((Path(os.environ["TMPDIR"])).glob("form_check_*/*")) == []  # no retry counter


def test_brief_form_file_none_withdraws_the_form(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    follow_up(call, "Form file: none\n")
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""


def test_brief_text_free_none_clears_the_list(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")
    call = stop_call(tmp_path, brief(f, p, f"Text-free: {tmp_path}/t.txt\n"), report="the quick brown fox jumps over")
    assert "quotes" in json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"]
    (tmp_path / "none").write_text("the quick brown fox jumps over\n")  # `none` must not be read as a glob
    follow_up(call, "Text-free: none\n")
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""


def load_form_check() -> ModuleType:
    spec = importlib.util.spec_from_file_location("form_check_under_test", HOOKS / "form_check.py")
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_post_agent_unchanged_branch_reports_a_text_free_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    f, p = form_files(tmp_path, PRISTINE)
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")

    def boom(*_a: object, **_k: object) -> int:
        raise OSError("unreadable")

    monkeypatch.setattr(mod, "text_free_count", boom)
    mod.post_agent(agent_call(tmp_path, brief(f, p, f"Text-free: {tmp_path}/t.txt\n"), "done"))
    msg = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "unchanged" in msg
    assert "text-free check DID NOT RUN: OSError" in msg


def test_validate_brief_without_files_still_needs_a_field_line(tmp_path: Path) -> None:
    prompt = "Form file: a.txt\nForm pristine: b.txt\n"
    launch = context(
        run("form_check.py", "post-agent", data=isolated_call(tmp_path, prompt, "worktree", "Async agent launched"))
    )
    assert launch.startswith("form check DID NOT RUN: form brief INVALID: no Form field line")


def test_launch_and_stop_parse_a_field_only_message_the_same_way(tmp_path: Path) -> None:
    prompt = "Form field: score\n"
    launch = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
    stop = json.loads(run("form_check.py", "subagent-stop", data=stop_call(tmp_path, prompt)).stdout)
    reason = "Form field without Form file or Form pristine"
    assert launch == f"form check DID NOT RUN: form brief INVALID: {reason}; fix the brief and relaunch"
    assert stop == {"systemMessage": f"form check DID NOT RUN: form brief INVALID: {reason}"}


def test_invalid_form_still_gets_the_text_free_check(tmp_path: Path) -> None:
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")
    prompt = f"Form file: {tmp_path}/form.txt\nText-free: {tmp_path}/t.txt\n"  # no pristine: invalid
    call = stop_call(tmp_path, prompt, report="the quick brown fox jumps over")
    out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
    assert out["decision"] == "block"
    assert "quotes 2 word sequences" in out["reason"]
    assert "Form pristine missing" in out["systemMessage"]


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        (
            "Form file: none\nForm file: x.txt\nForm pristine: y\nForm field: a\n",
            "form brief INVALID: Form file: none mixed",
        ),
        (
            "Form file: a\nForm pristine: b\nForm field: c\nText-free: none\nText-free: t\n",
            "text-free check DID NOT RUN: Text-free: none mixed",
        ),
    ],
)
def test_none_mixed_with_real_values_is_invalid(tmp_path: Path, lines: str, reason: str) -> None:
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, lines, "", True)))
    assert reason in msg


def test_pristine_and_field_none_are_ordinary_values(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, PRISTINE)
    prompt = f"Form file: {f}\nForm pristine: none\nForm field: none\n"
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
    assert "form brief INVALID: none does not exist" in msg


def test_retry_counter_is_keyed_by_the_form_and_removed_when_invalid(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    other = tmp_path / "other.txt"
    other.write_text("title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    for n in (1, 2):
        assert f"try {n} of 3" in json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"]
    follow_up(call, brief(other, p))  # a replaced form starts at try 1
    assert "try 1 of 3" in json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"]
    folder = Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}"
    assert len(list(folder.iterdir())) == 1  # one counter per agent
    follow_up(call, f"Form file: {other}\nForm pristine: {p}\n")  # same form, now invalid: said, counter removed
    out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
    assert "systemMessage" in out
    assert list(folder.iterdir()) == []


def test_valid_form_with_invalid_text_free_still_gets_the_structural_check(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")
    prompt = brief(f, p, f"Text-free: none\nText-free: {tmp_path}/t.txt\n")
    out = json.loads(
        run(
            "form_check.py", "subagent-stop", data=stop_call(tmp_path, prompt, report="the quick brown fox jumps over")
        ).stdout
    )
    assert "line 3 changed" in out["reason"]  # the structural check runs
    assert "quotes" not in out["reason"]  # the invalid Text-free set is not checked
    assert "Text-free: none mixed" in out["systemMessage"]


def test_both_invalid_reasons_are_reported_together(tmp_path: Path) -> None:
    prompt = "Form file: a\nText-free: none\nText-free: t\n"
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
    assert msg == (
        "form check DID NOT RUN: form brief INVALID: Form pristine missing; "
        "text-free check DID NOT RUN: Text-free: none mixed with other values; fix the brief and relaunch"
    )


def test_retry_counter_returning_to_the_first_form_restarts_and_spellings_share(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    other = tmp_path / "other.txt"
    other.write_text("title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))

    def tries() -> str:
        return json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"]

    assert "try 1 of 3" in tries()
    assert "try 2 of 3" in tries()
    follow_up(call, brief(other, p))
    assert "try 1 of 3" in tries()
    follow_up(call, brief(f, p))  # back to form A: restarts, no memory of the earlier tries
    assert "try 1 of 3" in tries()
    follow_up(call, brief(Path(str(tmp_path) + "/./form.txt"), Path(str(tmp_path) + "/sub/../pristine.txt")))
    assert "try 2 of 3" in tries()  # another spelling of the same form shares the count


def test_isolated_text_free_validation_error_is_reported_with_instructions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    f, p = form_files(tmp_path, PRISTINE)
    (tmp_path / "t.txt").write_text("x\n")

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(mod, "validate_textfree", boom)
    mod.post_agent(isolated_call(tmp_path, brief(f, p, f"Text-free: {tmp_path}/t.txt\n"), "worktree"))
    msg = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "text-free check DID NOT RUN: OSError" in msg
    assert "run this there" in msg


def test_post_agent_text_free_only_invalid_brief_says_so(tmp_path: Path) -> None:
    prompt = "Text-free: none\nText-free: t.txt\n"
    launch = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
    assert launch == "text-free check DID NOT RUN: Text-free: none mixed with other values; fix the brief and relaunch"
    done = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "done")))
    assert done == "text-free check DID NOT RUN: Text-free: none mixed with other values; fix the brief"


def test_post_agent_valid_form_with_invalid_text_free_still_checks_the_file(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    prompt = brief(f, p, "Text-free: none\nText-free: t.txt\n")
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "done")))
    assert "form check FAILED" in msg
    assert "line 3 changed" in msg
    assert msg.endswith("text-free check DID NOT RUN: Text-free: none mixed with other values; fix the brief")


def test_post_agent_finished_agent_with_an_incomplete_form_is_told_to_fix_the_brief(tmp_path: Path) -> None:
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")
    prompt = f"Form file: a.txt\nText-free: {tmp_path}/t.txt\n"  # no pristine: invalid
    msg = context(
        run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "the quick brown fox jumps over"))
    )
    assert msg.startswith("form check DID NOT RUN: form brief INVALID: Form pristine missing; fix the brief")
    assert "the report quotes 2 word sequences" in msg  # the Text-free part still ran
    launch = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
    assert launch == "form check DID NOT RUN: form brief INVALID: Form pristine missing; fix the brief and relaunch"


def test_subagent_stop_says_each_part_that_did_not_run(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    both = stop_call(tmp_path, "Form file: a\nText-free: none\nText-free: t\n")
    msg = json.loads(run("form_check.py", "subagent-stop", data=both).stdout)["systemMessage"]
    assert msg == (
        "form check DID NOT RUN: form brief INVALID: Form pristine missing; "
        "text-free check DID NOT RUN: Text-free: none mixed with other values"
    )
    only_tf = stop_call(tmp_path, brief(f, p, "Text-free: none\nText-free: t\n"))
    msg = json.loads(run("form_check.py", "subagent-stop", data=only_tf).stdout)["systemMessage"]
    assert msg == "text-free check DID NOT RUN: Text-free: none mixed with other values"


def test_form_key_survives_an_unresolvable_path(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    prompt = f"Form file: {tmp_path}/bad\x00name\nForm pristine: {p}\nForm field: score\n"
    call = stop_call(tmp_path, prompt)
    r = run("form_check.py", "subagent-stop", data=call)
    assert r.returncode == 0
    assert "Traceback" not in r.stderr
    assert (
        load_form_check()
        ._form_key(  # noqa: SLF001 -- the hook's own key function
            {"file": f"{tmp_path}/bad\x00name", "pristine": str(p), "fields": []}, tmp_path
        )
        .startswith(f"{tmp_path}/bad")
    )


def test_withdrawing_the_form_removes_the_counter_so_a_later_form_restarts(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))

    def tries() -> str:
        return json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"]

    assert "try 1 of 3" in tries()
    assert "try 2 of 3" in tries()
    follow_up(call, "Form file: none\n")
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""
    folder = Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}"
    assert list(folder.iterdir()) == []
    follow_up(call, brief(f, p))
    assert "try 1 of 3" in tries()


TF_NOTE = "text-free check DID NOT RUN"


def test_round21_valid_form_with_mixed_none_and_a_missing_glob_has_one_text_free_note(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, PRISTINE)
    prompt = brief(f, p, "Text-free: none\nText-free: nothing/*.txt\n")
    for call in (
        agent_call(tmp_path, prompt, "", True),
        isolated_call(tmp_path, prompt, "worktree", "Async agent launched"),
    ):
        msg = context(run("form_check.py", "post-agent", data=call))
        assert msg.count(TF_NOTE) == 1
        assert "mixed with other values" in msg  # the glob was never looked at
        assert "matches no file" not in msg
    f.write_text("title\nscore: 3\nnote\nscore: 1\n")
    done = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "done")))  # a finished agent
    assert done.startswith("form check ok")
    assert done.count(TF_NOTE) == 1


def test_round21_form_invalid_with_a_typo_glob_notes_the_text_free_part(tmp_path: Path) -> None:
    prompt = "Form file: a\nText-free: nothing/*.txt\n"
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", True)))
    assert msg == (
        "form check DID NOT RUN: form brief INVALID: Form pristine missing; "
        "text-free check DID NOT RUN: a Text-free glob matches no file; fix the brief and relaunch"
    )


def test_round21_by_hand_command_only_for_a_complete_form(tmp_path: Path) -> None:
    for prompt in ("Form file: a\nForm pristine: b\n", "Form field: score\n"):  # no field line / only a field line
        msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "done")))
        assert msg.endswith("; fix the brief"), prompt
        assert "form_check.py check" not in msg


def test_round21_an_ordinary_agent_stop_makes_no_counter_folder(tmp_path: Path) -> None:
    run("form_check.py", "subagent-stop", data=stop_call(tmp_path, "just do things"))
    assert not (Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}").exists()


def test_round21_withdrawing_the_form_but_keeping_text_free_removes_the_counter(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")
    call = stop_call(tmp_path, brief(f, p))
    run("form_check.py", "subagent-stop", data=call)
    folder = Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}"
    (counter,) = list(folder.iterdir())
    follow_up(call, f"Form file: none\nText-free: {tmp_path}/t.txt\n")
    call["last_assistant_message"] = "a summary in other words"
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""
    assert not counter.exists()


def test_round22_a_failed_file_check_still_reports_quoted_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("gone")

    monkeypatch.setattr(mod, "check", boom)
    prompt = brief(f, p, f"Text-free: {tmp_path}/t.txt\n")
    mod.post_agent(agent_call(tmp_path, prompt, "the quick brown fox jumps over"))
    msg = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "form check DID NOT RUN: OSError" in msg
    assert "the report quotes 2 word sequences" in msg


def test_round22_a_missing_counter_folder_is_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = load_form_check()
    monkeypatch.setattr(tempfile, "tempdir", os.environ["TMPDIR"])
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")

    def boom(*_a: object) -> int:
        raise AssertionError("the counter was read")

    monkeypatch.setattr(mod, "_tries", boom)
    monkeypatch.setattr(sys, "stdin", None)
    assert mod._counter(stop_call(tmp_path, brief(f, p))) is None  # noqa: SLF001 -- the hook's own helper
    mod.subagent_stop(stop_call(tmp_path, brief(f, p)))  # a clean form: nothing to count, nothing read
    assert not (Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}").exists()


def test_round22_a_linked_counter_folder_is_refused_even_for_reading(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    mod = load_form_check()
    monkeypatch.setattr(tempfile, "tempdir", os.environ["TMPDIR"])
    (Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}").symlink_to(tmp_path_factory.mktemp("elsewhere"))
    with pytest.raises(OSError, match="unsafe counter folder"):
        mod._counter({"session_id": "s", "agent_id": "a"})  # noqa: SLF001


def test_round22_project_roots_is_computed_once_per_hook_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    (tmp_path / "t.txt").write_text("alpha\n")
    real, calls = mod.project_roots, []

    def counting(cwd: Path) -> list[Path]:
        calls.append(cwd)
        return real(cwd)

    monkeypatch.setattr(mod, "project_roots", counting)
    prompt = brief(f, p, f"Text-free: {tmp_path}/t.txt\n")
    mod.post_agent(agent_call(tmp_path, prompt, "done"))
    assert len(calls) == 1
    capsys.readouterr()
    calls.clear()
    mod.subagent_stop(stop_call(tmp_path, prompt))
    assert len(calls) == 1


def test_round22_finished_agent_with_text_free_only_notrun_is_told_to_fix_the_brief(tmp_path: Path) -> None:
    prompt = "Text-free: nothing/*.txt\n"
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "done")))
    assert msg == "text-free check DID NOT RUN: a Text-free glob matches no file; fix the brief"


def test_round22_exhausted_retries_keep_the_counter_until_the_form_changes(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    for _ in range(3):
        run("form_check.py", "subagent-stop", data=call)
    folder = Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}"
    (counter,) = list(folder.iterdir())
    assert "retries used up" in json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["systemMessage"]
    assert counter.exists()
    assert counter.read_text().endswith("\n3")


def test_round23_changing_only_the_fields_resets_the_counter(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))

    def tries() -> str:
        return json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["reason"]

    assert "try 1 of 3" in tries()
    assert "try 2 of 3" in tries()
    follow_up(call, f"Form file: {f}\nForm pristine: {p}\nForm field: ^score: .*\nForm field: ^title$\n")
    assert "try 1 of 3" in tries()  # same files, other fields: a new form


def test_round23_a_brief_fault_stays_a_note_at_stop(tmp_path: Path) -> None:
    call = stop_call(tmp_path, "Form file: a\n")
    out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
    assert "decision" not in out
    assert "Form pristine missing" in out["systemMessage"]


def test_round23_quoted_text_in_the_notrun_and_except_branches_uses_the_failed_wording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")
    report = "the quick brown fox jumps over"
    failed = "text-free check FAILED: the report quotes 2 word sequences from protected text; reject this agent's work"
    prompt = f"Form file: a.txt\nText-free: {tmp_path}/t.txt\n"  # form invalid: NOTRUN branch
    assert failed in context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, report)))
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("gone")

    monkeypatch.setattr(mod, "check", boom)  # the except branch
    mod.post_agent(agent_call(tmp_path, brief(f, p, f"Text-free: {tmp_path}/t.txt\n"), report))
    assert failed in json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]


def test_round23_valid_running_form_with_a_bad_glob_says_fix_the_brief_once(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    prompt = brief(f, p, "Text-free: nothing/*.txt\n")
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "done")))
    assert msg.startswith("form check ok")
    assert msg.count("fix the brief") == 1
    both = "Form file: a\nText-free: nothing/*.txt\n"  # a form fault and a glob fault: still once
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, both, "done")))
    assert msg.count("fix the brief") == 1


def test_round23_project_roots_is_not_computed_when_no_part_needs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    f, p = form_files(tmp_path, PRISTINE)
    calls: list[Path] = []
    monkeypatch.setattr(mod, "project_roots", lambda cwd: calls.append(cwd) or [cwd])
    mod.post_agent(isolated_call(tmp_path, brief(f, p), "remote", "Async agent launched"))
    assert calls == []
    assert "pushed branch" in capsys.readouterr().out


def test_round23_retries_used_up_with_problems_left_says_so(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    for _ in range(3):
        run("form_check.py", "subagent-stop", data=call)
    out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
    assert out == {"systemMessage": "form check still failing (retries used up); check the agent's work yourself"}


def _unreadable(monkeypatch: pytest.MonkeyPatch, mod: ModuleType, target: Path) -> None:
    real = mod.Path.open

    def opener(self: Path, *a: object, **k: object) -> object:
        if self.resolve() == target.resolve():
            raise PermissionError(13, "denied", str(target))
        return real(self, *a, **k)

    monkeypatch.setattr(mod.Path, "open", opener)


def _stop_in_process(mod: ModuleType, call: dict, capsys: pytest.CaptureFixture[str]) -> dict:
    mod.subagent_stop(call)
    out = capsys.readouterr().out
    return json.loads(out) if out else {}


def test_subagent_stop_notes_a_pristine_deleted_while_the_agent_runs_without_blocking(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""
    p.unlink()
    out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
    assert "decision" not in out
    assert "form check DID NOT RUN" in out["systemMessage"]
    assert "pristine.txt does not exist" in out["systemMessage"]
    assert not (Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}").exists()  # counter untouched


def test_subagent_stop_notes_an_unreadable_pristine_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    monkeypatch.setattr(tempfile, "tempdir", os.environ["TMPDIR"])
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")

    def boom(*_a: object, **_k: object) -> None:
        raise PermissionError(13, "denied", str(p))

    monkeypatch.setattr(mod, "_lines", boom)
    out = _stop_in_process(mod, stop_call(tmp_path, brief(f, p)), capsys)
    assert "decision" not in out
    assert "is not readable" in out["systemMessage"]


def test_post_agent_a_missing_pristine_is_a_note(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nnote\nscore: 1\n")
    p.unlink()
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), "")))
    assert "form check DID NOT RUN" in msg
    assert "form check FAILED" not in msg


def test_the_retries_used_up_note_names_what_still_fails(tmp_path: Path) -> None:
    (tmp_path / "t.txt").write_text("the quick brown fox jumps over\n")
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    quote = "the quick brown fox jumps over"
    for extra, report, expect in (
        ("", "done", "form check still failing"),
        (f"Text-free: {tmp_path}/t.txt\n", "done", "form check still failing"),
        (f"Text-free: {tmp_path}/t.txt\n", quote, "form check and text-free check still failing"),
    ):
        call = stop_call(tmp_path, brief(f, p, extra), report)
        call["agent_id"] = f"agent-{expect[:12]}-{len(extra)}-{len(report)}"
        for _ in range(3):
            run("form_check.py", "subagent-stop", data=call)
        out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
        assert out["systemMessage"].startswith(expect)
    f.write_text(
        "title\nscore: 3\nnote\nscore: 1\n"
    )  # the form is clean, the report still quotes: only the text-free check fails
    call = stop_call(tmp_path, brief(f, p, f"Text-free: {tmp_path}/t.txt\n"), quote)
    call["agent_id"] = "only-text-free"
    for _ in range(3):
        run("form_check.py", "subagent-stop", data=call)
    out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
    assert out["systemMessage"].startswith("text-free check still failing")


def test_the_form_key_keeps_the_brief_order_of_the_fields(tmp_path: Path) -> None:
    mod = load_form_check()
    one = {"file": "a", "pristine": "b", "fields": ["x", "y"]}
    two = {"file": "a", "pristine": "b", "fields": ["y", "x"]}
    assert mod._form_key(one, tmp_path) != mod._form_key(two, tmp_path)
    assert mod._form_key(one, tmp_path).endswith("x\x1fy")


def test_post_agent_launch_with_one_file_named_twice_is_a_brief_fault(tmp_path: Path) -> None:
    f, _ = form_files(tmp_path, FILLED)
    prompt = brief(f, tmp_path / "." / "form.txt")
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "", background=True)))
    assert "Form file and Form pristine are the same file" in msg
    assert "fix the brief and relaunch" in msg


def test_subagent_stop_notes_an_oserror_without_a_filename_and_keeps_the_counter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    monkeypatch.setattr(tempfile, "tempdir", os.environ["TMPDIR"])
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    assert _stop_in_process(mod, call, capsys)["decision"] == "block"  # try 1 counted
    folder = Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}"
    before = [(c.name, c.read_text()) for c in folder.iterdir()]

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("gone")

    monkeypatch.setattr(mod, "check", boom)
    out = _stop_in_process(mod, call, capsys)
    assert "decision" not in out
    assert "form check DID NOT RUN: OSError" in out["systemMessage"]
    assert [(c.name, c.read_text()) for c in folder.iterdir()] == before


FILLED = "title\nscore: 3\nnote\nscore: 1\n"


def test_subagent_stop_accepts_a_form_file_that_was_a_link_at_launch_and_is_filled(tmp_path: Path) -> None:
    real = tmp_path / "real.txt"
    real.write_text(FILLED)
    f, p = tmp_path / "form.txt", tmp_path / "pristine.txt"
    p.write_text(PRISTINE)
    f.symlink_to(real)
    call = stop_call(tmp_path, brief(f, p))
    assert run("form_check.py", "subagent-stop", data=call).stdout == ""
    assert "form check ok" in context(run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), "")))


def test_post_agent_launch_with_a_hard_linked_form_file_is_a_brief_fault(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, FILLED)
    f.unlink()
    os.link(p, f)
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), "", background=True)))
    assert "Form file and Form pristine are the same file" in msg
    assert "fix the brief and relaunch" in msg


def test_subagent_stop_keeps_the_counter_when_the_pristine_goes_missing_at_the_cap(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    for _ in range(3):
        run("form_check.py", "subagent-stop", data=call)
    folder = Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}"
    before = [(c.name, c.read_text()) for c in folder.iterdir()]
    assert len(before) == 1
    p.unlink()
    out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
    assert "decision" not in out
    assert "does not exist" in out["systemMessage"]
    assert [(c.name, c.read_text()) for c in folder.iterdir()] == before


def test_subagent_stop_keeps_the_counter_when_the_text_free_part_cannot_run(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    run("form_check.py", "subagent-stop", data=call)
    folder = Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}"
    before = [(c.name, c.read_text()) for c in folder.iterdir()]
    f.write_text(FILLED)  # the form is clean, but a Text-free glob matches nothing: that part did not run
    clean = stop_call(tmp_path, brief(f, p, "Text-free: nothing/*.txt\n"))
    out = json.loads(run("form_check.py", "subagent-stop", data=clean).stdout)
    assert "text-free check DID NOT RUN" in out["systemMessage"]
    assert [(c.name, c.read_text()) for c in folder.iterdir()] == before


def _counter_files() -> list[tuple[str, str]]:
    folder = Path(os.environ["TMPDIR"]) / f"form_check_{os.getuid()}"
    return [(c.name, c.read_text()) for c in folder.iterdir()] if folder.exists() else []


def _first_try(tmp_path: Path) -> tuple[Path, Path, dict]:
    """A form that fails once (a counted try), so a later stop has a counter to keep."""
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    assert json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["decision"] == "block"
    assert len(_counter_files()) == 1
    return f, p, call


def _noted_not_blocked(call: dict, *words: str) -> dict:
    before = _counter_files()
    out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
    assert "decision" not in out
    assert "form check DID NOT RUN" in out["systemMessage"]
    for w in words:
        assert w in out["systemMessage"]
    assert _counter_files() == before
    return out


def test_subagent_stop_notes_a_deleted_form_file_without_blocking_and_keeps_the_counter(tmp_path: Path) -> None:
    f, _, call = _first_try(tmp_path)
    f.unlink()
    _noted_not_blocked(call, "form.txt does not exist", "check the agent's work yourself")


def test_subagent_stop_notes_an_unreadable_form_file_without_blocking_and_keeps_the_counter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    monkeypatch.setattr(tempfile, "tempdir", os.environ["TMPDIR"])
    f, p = form_files(tmp_path, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(tmp_path, brief(f, p))
    assert _stop_in_process(mod, call, capsys)["decision"] == "block"
    before = _counter_files()
    _unreadable(monkeypatch, mod, f)
    out = _stop_in_process(mod, call, capsys)
    assert "decision" not in out
    assert "form.txt is not readable" in out["systemMessage"]
    assert _counter_files() == before


def test_subagent_stop_notes_an_oserror_from_the_check_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    monkeypatch.setattr(tempfile, "tempdir", os.environ["TMPDIR"])
    f, p = form_files(tmp_path, FILLED)

    def gone(*_a: object, **_k: object) -> None:
        raise FileNotFoundError(2, "no such file", str(f))

    monkeypatch.setattr(mod, "check", gone)  # deleted between the plan and the check
    out = _stop_in_process(mod, stop_call(tmp_path, brief(f, p)), capsys)
    assert "decision" not in out
    assert f"form check DID NOT RUN: {f} does not exist; check the agent's work yourself" in out["systemMessage"]


def test_post_agent_a_missing_form_file_is_checked_by_hand_for_a_finished_agent_and_a_brief_fault_at_launch(
    tmp_path: Path,
) -> None:
    f, p = form_files(tmp_path, FILLED)
    f.unlink()
    done = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), "")))
    assert f"form check DID NOT RUN: {f} does not exist" in done  # after launch: the files, not the brief
    assert "brief INVALID" not in done
    assert "check the agent's work yourself" in done
    assert "FAILED" not in done
    assert "reject" not in done
    launch = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), "", background=True)))
    assert f"form check DID NOT RUN: form brief INVALID: {f} does not exist" in launch
    assert "fix the brief and relaunch" in launch


def test_post_agent_a_finished_agent_with_both_files_present_gets_the_by_hand_command(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, FILLED)
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p, "Form field: (x\n"), "")))
    assert "form_check.py check" in msg


def test_a_bad_text_free_part_still_says_fix_the_brief_once_beside_a_missing_form_file(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, FILLED)
    f.unlink()
    msg = context(
        run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p, "Text-free: nothing/*.txt\n"), ""))
    )
    assert "form check DID NOT RUN" in msg
    assert msg.count("fix the brief") == 1


def test_a_missing_form_file_and_a_missing_pristine_are_both_said_without_a_block(tmp_path: Path) -> None:
    f, p = form_files(tmp_path, FILLED)
    f.unlink()
    p.unlink()
    out = json.loads(run("form_check.py", "subagent-stop", data=stop_call(tmp_path, brief(f, p))).stdout)
    assert "decision" not in out
    assert f"{f} does not exist; {p} does not exist" in out["systemMessage"]
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), "", background=True)))
    assert f"{f} does not exist; {p} does not exist" in msg
    assert "fix the brief and relaunch" in msg


def test_a_form_file_linked_to_the_pristine_copy_is_never_a_block(tmp_path: Path) -> None:
    f, p, call = _first_try(tmp_path)
    f.unlink()
    f.symlink_to(p)
    _noted_not_blocked(call, "same file; fix the brief or check the agent's work yourself")
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, brief(f, p), "")))
    assert "form check DID NOT RUN: Form file and Form pristine are the same file; fix the brief or" in msg
    assert "brief INVALID" not in msg
    assert "reject" not in msg
    assert "form_check.py check" not in msg
    f.unlink()
    os.link(p, f)  # a hard link is the same file as well
    _noted_not_blocked(call, "same file; fix the brief or check the agent's work yourself")


def test_a_foreground_brief_naming_one_file_twice_says_did_not_run_and_never_reject(tmp_path: Path) -> None:
    f, _ = form_files(tmp_path, FILLED)
    prompt = brief(f, tmp_path / "." / "form.txt")
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "")))
    assert "form check DID NOT RUN" in msg
    assert (
        "form check DID NOT RUN: Form file and Form pristine are the same file; fix the brief or check the agent's "
        "work yourself"
    ) in msg
    assert "brief INVALID" not in msg
    assert "reject" not in msg
    assert "form_check.py check" not in msg  # a by-hand check of one file against itself says nothing
    out = json.loads(run("form_check.py", "subagent-stop", data=stop_call(tmp_path, prompt)).stdout)
    assert "decision" not in out
    assert "same file; fix the brief or check the agent's work yourself" in out["systemMessage"]


def test_a_form_file_linked_outside_the_project_is_noted_not_blocked(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text(FILLED)
    f, p = form_files(root, "title\nscore: 3\nCHANGED\nscore: 1\n")
    call = stop_call(root, brief(f, p))
    assert json.loads(run("form_check.py", "subagent-stop", data=call).stdout)["decision"] == "block"
    f.unlink()
    f.symlink_to(outside)
    _noted_not_blocked(call, "form.txt is outside the project root")
    msg = context(run("form_check.py", "post-agent", data=agent_call(root, brief(f, p), "")))
    assert "DID NOT RUN" in msg
    assert "FAILED" not in msg
    assert "form_check.py check" not in msg  # the by-hand command would read outside the project


def test_a_dangling_form_link_is_noted_as_missing(tmp_path: Path) -> None:
    f, p, call = _first_try(tmp_path)
    f.unlink()
    f.symlink_to(tmp_path / "gone.txt")
    _noted_not_blocked(call, "form.txt does not exist")


def test_a_directory_for_either_file_is_noted_as_not_a_file(tmp_path: Path) -> None:
    f, p, call = _first_try(tmp_path)
    f.unlink()
    f.mkdir()
    _noted_not_blocked(call, "form.txt is not a file")
    f.rmdir()
    f.write_text("title\nscore: 3\nCHANGED\nscore: 1\n")
    p.unlink()
    p.mkdir()
    _noted_not_blocked(call, "pristine.txt is not a file")


def test_swapping_the_form_file_for_a_link_does_not_reset_the_counter(tmp_path: Path) -> None:
    f, p, call = _first_try(tmp_path)
    moved = tmp_path / "moved.txt"
    f.rename(moved)
    f.symlink_to(moved)
    out = json.loads(run("form_check.py", "subagent-stop", data=call).stdout)
    assert "try 2 of 3" in out["reason"]
    assert len(_counter_files()) == 1


def test_post_agent_an_isolated_launch_compares_and_stats_nothing(tmp_path: Path) -> None:
    prompt = brief(tmp_path / "nope.txt", tmp_path / "nope.txt")  # missing and the same file: nothing is looked at
    call = agent_call(tmp_path, prompt, "", background=True)
    call["tool_input"]["isolation"] = "worktree"
    msg = context(run("form_check.py", "post-agent", data=call))
    assert "isolated worktree" in msg
    assert "DID NOT RUN" not in msg
    assert "same file" not in msg


def test_a_form_spelled_alike_after_normalising_but_resolving_apart_is_not_the_same_file(tmp_path: Path) -> None:
    other = tmp_path / "other"
    (other / "dir").mkdir(parents=True)
    (tmp_path / "link").symlink_to(other / "dir")
    (other / "form.txt").write_text(FILLED)  # link/../form.txt really is other/form.txt
    pristine = tmp_path / "form.txt"
    pristine.write_text(PRISTINE)
    prompt = f"Form file: {tmp_path}/link/../form.txt\nForm pristine: {pristine}\nForm field: {FIELD}\n"
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "")))
    assert "same file" not in msg
    assert "form check ok" in msg


def test_the_same_file_test_ignores_a_path_that_is_not_valid(tmp_path: Path) -> None:
    mod = load_form_check()
    assert mod._same_file(tmp_path / "a\0b", tmp_path / "c") is False


def test_the_form_key_tells_apart_forms_reached_through_a_symlinked_folder(tmp_path: Path) -> None:
    mod = load_form_check()
    other = tmp_path / "other"
    (other / "dir").mkdir(parents=True)
    (tmp_path / "link").symlink_to(other / "dir")
    plain = {"file": "form.txt", "pristine": "p.txt", "fields": ["x"]}
    odd = {"file": "link/../form.txt", "pristine": "p.txt", "fields": ["x"]}  # really other/form.txt
    assert mod._form_key(plain, tmp_path) != mod._form_key(odd, tmp_path)


def test_subagent_stop_names_the_file_of_an_oserror_that_has_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    monkeypatch.setattr(tempfile, "tempdir", os.environ["TMPDIR"])
    f, p = form_files(tmp_path, FILLED)

    def denied(*_a: object, **_k: object) -> None:
        raise PermissionError(13, "denied", str(f))

    monkeypatch.setattr(mod, "check", denied)
    out = _stop_in_process(mod, stop_call(tmp_path, brief(f, p)), capsys)
    assert f"{f} is not readable; check the agent's work yourself" in out["systemMessage"]


def test_subagent_stop_names_the_brief_spelling_of_the_file_and_the_type_of_other_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    monkeypatch.setattr(tempfile, "tempdir", os.environ["TMPDIR"])
    form_files(tmp_path, FILLED)
    call = stop_call(tmp_path, brief(Path("form.txt"), Path("pristine.txt")))  # relative, as a brief may spell it

    def denied(*_a: object, **_k: object) -> None:
        raise PermissionError(13, "denied", str(tmp_path / "form.txt"))

    monkeypatch.setattr(mod, "check", denied)
    msg = _stop_in_process(mod, call, capsys)["systemMessage"]
    assert "form check DID NOT RUN: form.txt is not readable; check" in msg
    assert str(tmp_path) not in msg  # the brief's spelling, not the resolved path

    def odd(*_a: object, **_k: object) -> None:
        raise IsADirectoryError(21, "is a directory", str(tmp_path / "form.txt"))

    monkeypatch.setattr(mod, "check", odd)
    msg = _stop_in_process(mod, call, capsys)["systemMessage"]
    assert "form.txt: IsADirectoryError; check" in msg
    assert str(tmp_path) not in msg
    assert "not readable" not in msg


def test_post_agent_names_the_brief_spelling_when_the_check_itself_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load_form_check()
    form_files(tmp_path, FILLED)

    def denied(*_a: object, **_k: object) -> None:
        raise PermissionError(13, "denied", str(tmp_path / "form.txt"))

    monkeypatch.setattr(mod, "check", denied)
    mod.post_agent(agent_call(tmp_path, brief(Path("form.txt"), Path("pristine.txt")), ""))
    msg = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "form check DID NOT RUN: form.txt is not readable" in msg
    assert str(tmp_path) not in msg
    assert msg.index("form check DID NOT RUN") < msg.index("check the file yourself")  # the reason, then what to do


@pytest.mark.parametrize(
    ("error", "words"),
    [
        (NotADirectoryError(20, "not a dir"), "does not exist"),
        (OSError(errno.ELOOP, "loop"), "is a link loop"),
        (OSError(errno.EIO, "io"), "OSError"),
    ],
)
def test_a_file_problem_is_worded_by_its_cause(error: OSError, words: str) -> None:
    assert load_form_check()._file_problem("form.txt", error) == f"form.txt {words}".replace(
        "form.txt OSError", "form.txt: OSError"
    )


def test_the_form_key_treats_a_plain_folder_detour_as_the_same_form(tmp_path: Path) -> None:
    mod = load_form_check()
    (tmp_path / "sub" / "deeper").mkdir(parents=True)
    plain = {"file": "sub/form.txt", "pristine": "p.txt", "fields": ["x"]}
    detour = {"file": "sub/deeper/../form.txt", "pristine": "p.txt", "fields": ["x"]}  # no link: the same file
    assert mod._form_key(plain, tmp_path) == mod._form_key(detour, tmp_path)


def test_a_same_file_hint_and_a_bad_text_free_part_say_fix_the_brief_once(tmp_path: Path) -> None:
    f, _ = form_files(tmp_path, FILLED)
    prompt = brief(f, f, "Text-free: nothing/*.txt\n")
    msg = context(run("form_check.py", "post-agent", data=agent_call(tmp_path, prompt, "")))
    assert "same file" in msg
    assert msg.count("fix the brief") == 1
