# SPDX-License-Identifier: AGPL-3.0-or-later
"""PreToolUse hook on Skill: refuse `code-review` aimed at a bare commit (round 6 F5).

The review skill reviews no diff for a bare commit and answers "(none)", which reads like a
pass. The hook denies that call with a reason; every other call, and any internal error,
passes silently (exit 0, no output).

Only the leading target words of the args count: after the level, the flags and
`--max-findings N`, tokens are read while each is a target (an existing path, a PR number,
`#<number>`, a branch name or something that resolves to a commit). The first token that is none
of these starts the prose of a brief, and nothing after it is checked, so a sha or `HEAD`
mentioned in the prose does not deny the call. A prose-first brief whose first word happens to
resolve to a commit (a hex-like word such as `added` that is a unique abbreviation of a sha, at
least 4 characters) is still denied; that is accepted.
"""

import contextlib
import json
import os
import subprocess
import sys

LEVELS = {"low", "medium", "high", "xhigh", "max", "ultra"}

REASON = (
    "code-review reviews no diff for a bare commit and reports '(none)', which reads like a "
    "pass (round 6 F5). Pass the PR number, the branch or the file paths instead, and record "
    "the review with deploy/review-record.py."
)


def _git(cwd: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd or None, capture_output=True, text=True, timeout=10, check=False)  # noqa: S603, S607 -- fixed git argv, no shell


def words(args: str) -> list[str]:
    """The args without levels, flags (any dash word) and `--max-findings N`; quotes and `,;:` trimmed."""
    out: list[str] = []
    skip = False
    for raw in args.split():
        if skip:
            skip = False
            continue
        if raw == "--max-findings":
            skip = True
            continue
        tok = raw.strip("'\"`").rstrip(",;:").strip("'\"`")
        if not tok or tok.startswith("-") or tok.lower() in LEVELS:
            continue
        out.append(tok)
    return out


def branch_names(cwd: str) -> set[str]:
    names: set[str] = set()
    refs = _git(cwd, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes")
    for ref in refs.stdout.split():
        if ref.startswith("refs/heads/"):
            names.add(ref[len("refs/heads/") :])
        elif not ref.endswith("/HEAD"):  # skip symbolic refs such as origin/HEAD
            short = ref.removeprefix("refs/remotes/")
            names.update((short, short.partition("/")[2]))
    return names


def is_bare_commit(cwd: str, tok: str, branches: set[str]) -> bool:
    """A target that is no PR number, path or branch name, yet resolves to a commit."""
    if tok.startswith("-") or tok.isdigit() or tok in branches:
        return False
    if os.path.exists(os.path.join(cwd or ".", tok)):  # noqa: PTH110 -- plain existence test
        return False
    probe = _git(cwd, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{tok}^{{commit}}")
    return probe.returncode == 0


def is_target(cwd: str, tok: str, branches: set[str]) -> bool:
    """Whether a word belongs to the leading targets rather than to the prose after them."""
    if tok.isdigit() or (tok.startswith("#") and tok[1:].isdigit()) or tok in branches:
        return True
    return os.path.exists(os.path.join(cwd or ".", tok)) or is_bare_commit(cwd, tok, branches)  # noqa: PTH110 -- plain existence test


def targets(cwd: str, args: str, branches: set[str]) -> list[str]:
    """The leading target words: read until the first word that is no target."""
    out: list[str] = []
    for tok in words(args):
        if not is_target(cwd, tok, branches):
            break
        out.append(tok)
    return out


def main() -> None:
    data = json.load(sys.stdin)
    tool_input = data.get("tool_input") or {}
    if tool_input.get("skill") != "code-review":
        return
    cwd = data.get("cwd") or ""
    branches = branch_names(cwd)
    for tok in targets(cwd, str(tool_input.get("args") or ""), branches):
        if is_bare_commit(cwd, tok, branches):
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "permissionDecision": "deny",
                            "permissionDecisionReason": REASON,
                        }
                    }
                )
            )
            return


if __name__ == "__main__":
    with contextlib.suppress(Exception):  # a broken hook must not block work
        main()
    sys.exit(0)
