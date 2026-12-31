# SPDX-License-Identifier: AGPL-3.0-or-later
"""PostToolUse hook on Bash: tell the agent when its branch picked up process changes from the base.

Round 6 F3: a branch rebased onto (or merged with) a base with new rules kept working to the old ones.

No reflog, no ORIG_HEAD, no command parsing. On every Bash call, in the worktree of the input cwd (not `main`, not
`spec/*`, not detached), the hook finds the branch's base: among the merge-bases of HEAD with `origin/main` and
`origin/spec/*`, the one that descends from all the others (the newest by committer date when they are unordered).

It keeps the last acknowledged base per (worktree, branch), not per session: a worktree has one session at a time, and
a base moved between sessions, say by a rebase in a terminal, goes to the next one. A sub-agent call (agent_id set)
keeps its own state under (worktree, branch, agent_id), starting from a copy of the main session's state when it has
none (written to its own file at once), and never writes the main one.
A reused path and branch name may give one extra report: accepted.

When the base moved forward, the hook lists the process files changed between the two and reports them once. The first
call of a (worktree, branch) only records the base; a base that moved sideways is recorded silently. A CLI mode,
`after_rebase.py --old REF --new REF`, lists them for a GitHub-side update-branch.
"""

import argparse
import contextlib
import fnmatch
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROCESS_PATHS = (
    "AGENTS.md",
    "CLAUDE.md",
    "openspec/WORKFLOW.md",
    ".claude/skills/*",
    ".claude/agents/*",
    ".claude/hooks/*",
    ".claude/settings.json",
    "deploy/gh/*",
    "deploy/review-record.py",
    "deploy/commit-paths.sh",
    "Makefile",
    ".pre-commit-config.yaml",
)
BASE_REFS = ("refs/remotes/origin/main", "refs/remotes/origin/spec")


def git(cwd: str | None, *args: str) -> str | None:
    p = subprocess.run(["git", *args], cwd=cwd or None, capture_output=True, text=True, timeout=15, check=False)  # noqa: S603, S607 -- fixed git argv, no shell
    return p.stdout.strip() if p.returncode == 0 else None


def process_files(cwd: str | None, old: str, new: str) -> list[str] | None:
    """The process files changed between two commits; None when git failed."""
    out = git(cwd, "diff", "--name-only", "--no-renames", "-z", old, new)
    if out is None:
        return None
    return [p for p in out.split("\0") if p and any(fnmatch.fnmatchcase(p, pat) for pat in PROCESS_PATHS)]


def is_ancestor(cwd: str, old: str, new: str) -> bool:
    """Whether `old` is an ancestor of `new`; False when git cannot tell (a stored sha that is gone or garbage)."""
    p = subprocess.run(  # noqa: S603 -- fixed git argv, no shell
        ["git", "merge-base", "--is-ancestor", old, new],  # noqa: S607 -- fixed git argv, no shell
        cwd=cwd,
        capture_output=True,
        timeout=15,
        check=False,
    )
    return p.returncode == 0


def base_of(tree: str) -> str | None:
    """The merge-base of HEAD with origin/main and origin/spec/* that descends from the others, else the newest."""
    refs = git(tree, "for-each-ref", "--format=%(refname)", *BASE_REFS)
    bases = {mb for ref in (refs or "").split() if (mb := git(tree, "merge-base", ref, "HEAD"))}
    if len(bases) < 2:
        return next(iter(bases), None)
    ordered = next((b for b in sorted(bases) if all(o == b or is_ancestor(tree, o, b) for o in bases)), None)
    if ordered:
        return ordered  # one base descends from all the others: that one, whatever the commit dates say
    out = git(tree, "rev-list", "--no-walk", "--format=%ct", *sorted(bases)) or ""
    dated: list[tuple[int, str]] = []
    lines = out.splitlines()
    for sha_line, stamp in zip(lines[::2], lines[1::2], strict=False):
        dated.append((int(stamp) if stamp.isdigit() else 0, sha_line.removeprefix("commit ")))
    return max(dated)[1] if dated else None


STALE_SECONDS = 30 * 24 * 3600
_pruned = False


def _prune(folder: Path) -> None:
    """Delete state files not touched for 30 days; once per process, errors ignored."""
    global _pruned  # noqa: PLW0603 -- once-per-call flag of a short-lived hook process
    if _pruned:
        return
    _pruned = True
    cutoff = time.time() - STALE_SECONDS
    with contextlib.suppress(OSError):
        for f in folder.iterdir():
            with contextlib.suppress(OSError):
                if f.is_file() and not f.is_symlink() and f.lstat().st_mtime < cutoff:
                    f.unlink()


def _state_file(*key: str) -> Path:
    """Where the acknowledged base is kept: a private folder of this user (0700, ours, not a link)."""
    folder = Path(tempfile.gettempdir()) / f"after_rebase_{os.getuid()}"
    folder.mkdir(mode=0o700, exist_ok=True)
    st = folder.lstat()
    if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
        print(f"after_rebase: refusing the state folder {folder}: a link or not ours", file=sys.stderr)
        raise OSError(f"unsafe state folder {folder}")
    if st.st_mode & 0o077:
        folder.chmod(0o700)
    return folder / hashlib.sha256("\0".join(key).encode()).hexdigest()[:16]


def _seen(state: Path) -> str:
    try:
        fd = os.open(state, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return ""
    with os.fdopen(fd) as fh:
        if os.fstat(fh.fileno()).st_uid != os.getuid():
            return ""  # trust only state files we own
        with contextlib.suppress(OSError):
            os.utime(fh.fileno())  # a state that is read stays alive for the 30-day prune
        return fh.read().strip()


def _remember(state: Path, value: str) -> None:
    fd = os.open(state, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(value)


def check(data: dict) -> str | None:
    """The message for a base that moved since the last call, or None."""
    cwd = data.get("cwd")
    if not cwd or not os.path.isdir(cwd):
        return None
    tree = git(cwd, "rev-parse", "--show-toplevel")
    branch = git(cwd, "symbolic-ref", "--short", "-q", "HEAD") if tree else None
    if not tree or not branch or branch == "main" or branch.startswith("spec/"):
        return None
    new = base_of(tree)
    if new is None:
        return None
    agent = str(data.get("agent_id") or "")
    state = _state_file(tree, branch, agent) if agent else _state_file(tree, branch)
    old = _seen(state)
    if agent and not old:
        old = _seen(_state_file(tree, branch))  # seed from the main session's base, kept in the agent's own file
        if old:
            _remember(state, old)
    _prune(state.parent)  # after the reads, which refresh the mtime
    if old == new:
        return None
    if not old or not is_ancestor(tree, old, new):
        _remember(state, new)  # first call, or the base was switched: nothing to report
        return None
    files = process_files(tree, old, new)
    if files is None:
        return None  # git failed: retry on the next call
    _remember(state, new)
    if not files:
        return None
    return (
        f"The base of {branch} in {tree} moved ({old[:9]}..{new[:9]}) and brought process changes: "
        f"{', '.join(files)}. Apply any new rule, lens or gate step in them to this branch's existing work "
        "before the gate, and note it in the gate record (round 6 F3)."
    )


def hook() -> None:
    msg = check(json.load(sys.stdin))
    if msg:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}}))


def cli() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", required=True)
    ap.add_argument("--new", required=True)
    ns = ap.parse_args()
    try:
        shas = []
        for ref in (ns.old, ns.new):
            sha = (
                None
                if ref.startswith("-")
                else git(None, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}")
            )
            if sha is None:
                print(f"after_rebase: not a commit: {ref!r}", file=sys.stderr)
                sys.exit(2)
            shas.append(sha)
        files = process_files(None, *shas)
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"after_rebase: git could not run ({type(exc).__name__})", file=sys.stderr)
        sys.exit(2)
    if files is None:
        print("after_rebase: git diff failed", file=sys.stderr)
        sys.exit(2)
    for path in files:
        print(path)


def main() -> None:
    if len(sys.argv) > 1:
        cli()
        return
    with contextlib.suppress(Exception):  # fail open
        hook()


if __name__ == "__main__":
    main()
    sys.exit(0)
