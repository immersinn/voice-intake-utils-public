# SPDX-License-Identifier: AGPL-3.0-or-later
"""Review records: proof that a code-review, security-review or ci-review ran on the diff (round 6, F5 and Q1).

Usage (stdlib only; run from the repository):
  python3 -I deploy/review-record.py new KIND TARGET... [--base REF] [--since REF] [--change NAME] [--dir DIR]
      [--user-ok TEXT]
  python3 -I deploy/review-record.py check FILE
  python3 -I deploy/review-record.py covers --base REF [--head REF] [--copilot-reviewed SHA]
  python3 -I deploy/review-record.py rounds [--branch NAME]

KIND is code-review, security-review or ci-review. TARGET is a PR number (all digits), a branch name, or file paths;
a bare commit id is refused, because code-review reviews no diff for one (round 6 F5). `new` writes a skeleton from
.claude/skills/github-pr/templates/review-record.md with the facts from git (base, head, the diff's files with line
counts) and prints its path; the agent that ran the review then fills in Files reviewed, Findings and the Verdict
(pass or findings). Base is --base, else origin/<base of the PR> for a PR number (gh); the diff is merge-base..HEAD,
or REF..HEAD with --since REF (the files changed since the last Copilot review, Q1). Without --base or a PR number,
--since alone is enough (Base is `-`). The record goes to --dir (only openspec/reviews,
openspec/changes/<change>/reviews or openspec/changes/archive/<dated-change>/reviews), else
openspec/changes/<change>/reviews/ (--change, or taken from a phase/<change>/<n> or chore/<change>/<topic> branch
when that change folder exists), else openspec/reviews/, as <date>-<kind>-<head7>.md.

`check` passes a record that is filled in: no placeholder left, a pass or findings verdict (pending and not-run both
fail), a target that is not a bare commit, a finding bullet when the verdict is findings, and every Diff file listed
under Files reviewed. It reads paths only, never file contents. `covers` passes when every file changed in
merge-base(REF, HEAD)..HEAD, except review records (openspec/reviews/*.md,
openspec/changes/[archive/]<change>/reviews/*.md that parse as one) and a change's own planning records (in
openspec/changes/[archive/]<change>/: tasks.md, HANDOFF.md, phase-*-uat-plan.md, questions/** and start-prompts/**;
also the top-level questions/**; design.md, proposal.md and specs/** are not exempt), is in the Diff files of a checked
code-review record committed in HEAD (the change's folder, every openspec/changes/*/reviews/, the archive's
openspec/changes/archive/<dated-change>/reviews/ and openspec/reviews/ only) whose Head is any commit in which the
PR's own diff of that file (against merge-base(REF, that commit), without hunk positions) equals the one at HEAD: a
rebase gives every commit a new id and keeps the PR's own diff, so a record survives it, and a file edited after the
record does not match. A whole-PR record at an older head and a --since record of the later fixes compose; a --since
record counts for a file only when the file's own diff at its Since is covered too (chained, by content). A record
whose Head, Since or Base is no longer in the object store covers nothing, with a note.
It lists the uncovered paths when it refuses. pr-copilot.sh asks it before requesting a round. With --copilot-reviewed
SHA (the last commit Copilot reviewed; pr-copilot.sh passes it only when that review left threads and none is
unresolved; it must be an ancestor of HEAD with no merge commit since, else exit 2) the files
changed in SHA..HEAD count as covered without a record, because they were changed in reply to Copilot and the next
Copilot round reviews them; the output lists them. Files unchanged since SHA still need a record (round 9 Q2).
Paths after a `--` are always paths (a deleted file, say); a bare token is a path when it exists or is in the diff.
A code-review record carries its Round: the branch's round count including that record. `new code-review` counts the
round when it writes the record (even a skeleton that is later thrown away), in
<git-common-dir>/voiceintake/review-rounds.json ({branch: [round and approval entries]}), shared by the worktrees of
a clone and never committed; `check` does not read or write it. `new code-review` is refused (exit 1, nothing
written) when the branch already has 3 round entries since its last approval, unless --user-ok TEXT, a one-line note
of the user's go-ahead and its date, is given: that logs an approval entry (a new window of 3), and the record says
`Approved: TEXT` (`-` otherwise). --user-ok is refused (exit 2) for other kinds and before the cap is reached. An
unreadable counter is refused (exit 2). A passing round restarts the window (round 10 F1): when the branch's previous
round's record (the path in the counter) is read from the working tree, passes `check` and says `Verdict: pass`, the new
round opens a new window of 3 (a `window` entry) without --user-ok; a record that is missing, unreadable, unfilled,
failing `check` or with verdict findings opens none (fail closed), so the cap still stops three rounds in a row
that find important issues. `rounds [--branch NAME]` prints `review_rounds: N of 3 in this window` for the branch
(the checked-out one by default), read-only, never writing the counter; N is 0 after a passing round. Never delete or
edit the counter without the user's confirmed request.
Records without Round or Approved stay valid; a Round must be `-` or a positive integer.
A record is a process check (the agent writes its Head and Verdict), not a security control.
Exit codes: 0 ok; 1 refused (check failed, covers nothing, bad target); 2 usage or git/gh error.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

MAX_ROUNDS = 3  # code-review rounds of one loop before the user must say go on
KINDS = ("code-review", "security-review", "ci-review")
VERDICTS = ("pass", "findings")
TEMPLATE = Path(__file__).resolve().parent.parent / ".claude/skills/github-pr/templates/review-record.md"
HEX = re.compile(r"[0-9a-f]{7,40}", re.IGNORECASE)
SHA = re.compile(r"[0-9a-f]{40}", re.IGNORECASE)
PLACEHOLDER = re.compile(r"\{\{[^}]*\}\}")
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
FIELD = re.compile(r"([A-Za-z]+): ?(.*)")
DIFF_LINE = re.compile(r"- (.+) \(\+(\S+) -(\S+)\)")
BRANCH_CHANGE = re.compile(r"(?:phase|chore)/([^/]+)/.+")
# the folders records live in: openspec/reviews, a change's reviews, an archived change's (`archive` is not a change)
RECORD_DIR = r"openspec/reviews|openspec/changes/(?:archive/[^/]+|(?!archive/)[^/]+)/reviews"
RECORD_PATH = re.compile(rf"(?:{RECORD_DIR})/[^/]+\.md")
# a change's own planning records change at every gate step and are not reviewed code: tasks.md, HANDOFF.md, the phase
# UAT plans, questions/ and start-prompts/ (design.md, proposal.md and specs/ state behaviour and stay covered); also
# the process rounds in the top-level questions/ and the retros in questions/retros/
CHANGE_DIR = r"openspec/changes/(?:archive/[^/]+|(?!archive/)[^/]+)"
PLANNING_PATH = re.compile(
    rf"{CHANGE_DIR}/(?:tasks\.md|HANDOFF\.md|phase-[^/]*-uat-plan\.md|(?:questions|start-prompts)/.+\.md)|questions/.+\.md"
)


LITERAL = {"GIT_LITERAL_PATHSPECS": "1"}  # a changed file named `a[b].md` is that file, not a glob


HEADER_KEEP = ("Binary files", "old mode", "new mode", "deleted file mode", "new file mode")


class Fail(Exception):
    """A refusal (exit 1) or an error (exit 2)."""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def is_pr_number(target: str) -> bool:
    return target.isascii() and target.isdigit()


def run(*cmd: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603 -- fixed argv, git and gh
            cmd, capture_output=True, text=True, errors="replace", check=False, env={**os.environ, **LITERAL}
        )
    except OSError as exc:
        raise Fail(f"cannot run {cmd[0]}: {exc}", 2) from exc


def git(*args: str) -> str:
    out = run("git", *args)
    if out.returncode != 0:
        raise Fail(f"git {' '.join(args)} failed: {out.stderr.strip()}", 2)
    return out.stdout


def git_ok(*args: str) -> bool:
    return run("git", *args).returncode == 0


def resolve(ref: str, what: str) -> str:
    """The commit sha of a ref given on the command line or read from a record; never lets a value act as an option."""
    if ref.startswith("-"):
        raise Fail(f"{what} {ref!r} starts with '-'", 2)
    out = run("git", "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}")
    if out.returncode != 0:
        raise Fail(f"{what} {ref!r} is not a commit", 2)
    return out.stdout.strip()


def branch_ref(name: str) -> str | None:
    """The full ref of a branch named `name` or `<remote>/<name>`: refs/heads/ first, then refs/remotes/."""
    if name == "HEAD" or name.startswith("-"):  # refs/remotes/<remote>/HEAD is a symbolic ref, not a branch
        return None
    if git_ok("show-ref", "--verify", "--quiet", f"refs/heads/{name}"):
        return f"refs/heads/{name}"
    remotes = run("git", "for-each-ref", "--format=%(refname)", "refs/remotes").stdout.splitlines()
    remotes = [r for r in remotes if not r.endswith("/HEAD")]
    if f"refs/remotes/{name}" in remotes:
        return f"refs/remotes/{name}"
    named = [r for r in remotes if r.split("/", 3)[3:] == [name]]
    return named[0] if len(named) == 1 else None


def is_branch(name: str) -> bool:
    return branch_ref(name) is not None


def bare_commit(target: str) -> bool:
    """A 7 to 40 hex id that resolves to a commit and is not a branch. All digits is a PR number."""
    if is_pr_number(target) or not HEX.fullmatch(target) or is_branch(target):
        return False
    return git_ok("rev-parse", "--verify", "--quiet", f"{target}^{{commit}}")


COMMIT_REASON = (
    "code-review reviews no diff for a bare commit; pass the PR number, the branch or file paths instead (round 6 F5)"
)


def infer_change_dir(top: Path) -> Path | None:
    branch = run("git", "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    match = BRANCH_CHANGE.fullmatch(branch)
    if match and match.group(1) != "archive" and Path(top, "openspec/changes", match.group(1)).is_dir():
        return Path("openspec/changes", match.group(1), "reviews")
    return None


def numstat(rev_range: str, paths: list[str]) -> list[tuple[str, str, str]]:
    args = ["diff", "--numstat", "--no-renames", "-z", rev_range]
    if paths:
        args += ["--", *paths]
    rows = []
    for entry in git(*args).split("\0"):
        if entry:
            added, deleted, path = entry.split("\t", 2)
            if "\n" in path or "\r" in path or path != path.strip():
                raise Fail(
                    "a changed file name has a line break or edge whitespace; it cannot be listed in a record", 1
                )
            rows.append((path, added, deleted))
    return rows


def classify(target: str, top: Path, cwd: Path, changed: set[str]) -> str:
    """pr, path, branch, commit (a bare commit in some spelling) or other (a name that is nothing)."""
    if is_pr_number(target):
        return "pr"
    absolute = Path(cwd, target).resolve()
    if absolute.exists():
        return "path"
    if absolute.is_relative_to(top) and absolute.relative_to(top).as_posix() in changed:
        return "path"
    if is_branch(target):
        return "branch"
    if not target.startswith("-") and git_ok(
        "rev-parse", "--verify", "--quiet", "--end-of-options", f"{target}^{{commit}}"
    ):
        return "commit"
    return "other"


def repo_path(target: str, top: Path, cwd: Path) -> str:
    try:
        return Path(cwd, target).resolve().relative_to(top).as_posix()
    except ValueError:
        raise Fail(f"{target} is outside the repository") from None


def counter_file() -> Path:
    """The per-clone round counter, shared by every worktree and never committed."""
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    return Path(common, "voiceintake", "review-rounds.json")


def branch_of() -> str:
    """The checked-out branch, or '' when HEAD is detached."""
    return run("git", "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()


def load_counter(path: Path) -> dict[str, list[dict[str, str]]]:
    """The counter's contents ({} when there is no file yet); a file that cannot be read is refused, never reset."""
    if not path.exists():
        return {}
    data: dict[str, list[dict[str, str]]] = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        valid = isinstance(data, dict) and all(
            isinstance(v, list) and all(isinstance(e, dict) for e in v) for v in data.values()
        )
    except OSError, ValueError:
        valid = False
    if not valid:
        raise Fail(
            f"the review counter {path} is unreadable or invalid; fix it, and do not delete it "
            "without the user's confirmed request",
            2,
        )
    return data


@contextlib.contextmanager
def counter_locked(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def save_counter(path: Path, data: dict[str, list[dict[str, str]]]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)


WINDOW_STARTS = ("approval", "window")  # entries that begin a new window: the user's go-ahead, a passing round


def window_of(entries: list[dict[str, str]]) -> list[dict[str, str]]:
    """The round entries after the branch's last approval or window restart."""
    last = max((i for i, e in enumerate(entries) if e.get("type") in WINDOW_STARTS), default=-1)
    return [e for e in entries[last + 1 :] if e.get("type") == "round"]


def archived_record(top: Path, rel: str) -> Path | None:
    """Where a change's record went when `openspec archive` moved the change's folder: the one file of the same name in
    `openspec/changes/archive/<date>-<change>/reviews/`. None unless exactly one exists."""
    parts = rel.split("/")
    if len(parts) != 5 or parts[:2] != ["openspec", "changes"] or parts[3] != "reviews" or parts[2] == "archive":
        return None
    found = [m for m in (top / "openspec/changes/archive").glob(f"*-{parts[2]}/reviews/{parts[4]}") if m.is_file()]
    return found[0].resolve() if len(found) == 1 else None


def last_round_passed(top: Path, entries: list[dict[str, str]]) -> bool:
    """True when the branch's previous round has a record in the working tree that passes `check` with Verdict: pass.
    Anything else (no round, no record path, a missing or unreadable file, a failing record, findings) is False."""
    rounds = [e for e in entries if e.get("type") == "round"]
    rel = rounds[-1].get("record") if rounds else None
    if not isinstance(rel, str) or not rel:
        return False
    path = (top / rel).resolve()
    if not path.is_relative_to(top) or not RECORD_PATH.fullmatch(path.relative_to(top).as_posix()):
        return False
    if not path.exists():  # moved by the change's archive
        moved = archived_record(top, rel)
        if (
            moved is None
            or not moved.is_relative_to(top)
            or not RECORD_PATH.fullmatch(moved.relative_to(top).as_posix())
        ):
            return False
        path, rel = moved, moved.relative_to(top).as_posix()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError, ValueError:
        return False
    fields = parse(text)[0]
    return fields.get("Kind") == "code-review" and fields.get("Verdict") == "pass" and not problems_of(text, rel)


def take_round(path: Path, top: Path, branch: str, head: str, user_ok: str, publish: Callable[[str], Path]) -> Path:
    """Write a new code-review record with `publish(round)` and count it as a round of the branch, both under the
    counter's lock: a record that cannot be written uses no round, and a round that cannot be saved leaves no record.
    The Round is the branch's round entries after adding it. Refuses a round when MAX_ROUNDS are in the window since the
    last approval or restart, unless --user-ok is given, which logs the approval (a new window); --user-ok before the
    window is full is refused."""
    with counter_locked(path):
        data = load_counter(path)
        entries = data.setdefault(branch, [])
        number = sum(e.get("type") == "round" for e in entries) + 1
        if last_round_passed(top, entries):  # a passing round restarts the window (round 10 F1)
            entries.append({"type": "window", "reason": "previous round passed", "head": head, "date": today()})
        full = len(window_of(entries)) >= MAX_ROUNDS
        if full and not user_ok:
            raise Fail(
                f"round {number} of this code-review loop; stop and ask the user (findings per round, whether they "
                "cluster in one component, the open findings; options: merge with known limits, simplify the design, "
                "or continue), then re-run with "
                f'--user-ok "<the user\'s answer and date>" (the counter is {path}; do not delete it without the '
                "user's confirmed request)"
            )
        if user_ok and not full:
            raise Fail("--user-ok is not needed yet: the cap is not reached", 2)
        dest = publish(str(number))
        if user_ok:
            entries.append({"type": "approval", "text": user_ok, "head": head, "date": today()})
        entries.append({"type": "round", "record": dest.relative_to(top).as_posix(), "head": head, "date": today()})
        try:
            save_counter(path, data)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return dest


def today() -> str:
    return datetime.date.today().isoformat()


def cmd_rounds(args: argparse.Namespace) -> int:
    """Print the branch's round count in its window; read-only (no lock, nothing written)."""
    top = Path(git("rev-parse", "--show-toplevel").strip()).resolve()
    os.chdir(top)
    branch = args.branch or branch_of()
    if not branch:
        raise Fail("HEAD is detached: name the branch with --branch")
    entries = load_counter(counter_file()).get(branch, [])
    if last_round_passed(top, entries):
        print(f"review_rounds: 0 of {MAX_ROUNDS} in this window (the last round passed)")
        return 0
    last = max((i for i, e in enumerate(entries) if e.get("type") in WINDOW_STARTS), default=-1)
    approved = " (approved window)" if last >= 0 and entries[last].get("type") == "approval" else ""
    print(f"review_rounds: {len(window_of(entries))} of {MAX_ROUNDS} in this window{approved}")
    return 0


def cmd_new(args: argparse.Namespace) -> int:
    if args.kind not in KINDS:
        raise Fail(f"unknown kind {args.kind!r}; use one of {', '.join(KINDS)}", 2)
    targets = list(dict.fromkeys(args.target))
    explicit = list(dict.fromkeys(args.explicit_paths))
    if not targets and not explicit:
        raise Fail("no target: pass a PR number, a branch or file paths", 2)
    if args.user_ok is not None and not args.user_ok.strip():
        raise Fail("--user-ok is empty: name the user's go-ahead and its date", 2)
    if args.user_ok is not None and args.kind != "code-review":
        raise Fail("--user-ok applies to code-review records only", 2)
    for value in [*targets, *explicit, args.change or "", args.user_ok or ""]:
        if any(not ch.isprintable() for ch in value):
            raise Fail(f"{value!r} holds a control character or line break")
    if sum(is_pr_number(t) for t in targets) > 1:
        raise Fail("more than one PR number: a record covers one PR")
    cwd = Path.cwd()
    top = Path(git("rev-parse", "--show-toplevel").strip()).resolve()
    os.chdir(top)  # git paths below are relative to the top, wherever the command ran
    branch, counter = "", Path()
    if args.kind == "code-review":
        branch = branch_of()
        if not branch:
            raise Fail("HEAD is detached: check out the PR's branch before a code-review record")
        counter = counter_file()
        load_counter(counter)  # an unreadable counter is refused before anything else
    since = resolve(args.since, "--since") if args.since else ""
    base_ref = resolve(args.base, "--base") if args.base else ""
    head = git("rev-parse", "HEAD").strip()
    pr = targets[0] if len(targets) == 1 and not explicit and is_pr_number(targets[0]) else ""
    if pr:
        out = run("gh", "pr", "view", pr, "--json", "baseRefName,headRefOid")
        try:
            info = json.loads(out.stdout) if out.returncode == 0 else {}
        except ValueError:
            info = {}
        if not info.get("baseRefName") or not info.get("headRefOid"):
            if not since:  # a --since record does not need the PR's base
                raise Fail(f"cannot read PR {pr}: {out.stderr.strip()}", 2)
        else:
            if info["headRefOid"] != head:
                raise Fail(f"check out PR {pr}'s head first: the record describes HEAD, not {info['headRefOid'][:7]}")
            if not base_ref:
                base_ref = resolve(f"origin/{info['baseRefName']}", "the base of the PR")
    if since:
        rev_range = f"{since}..HEAD"
    elif base_ref:
        rev_range = f"{git('merge-base', base_ref, 'HEAD').strip()}..HEAD"
    else:
        raise Fail("no base to diff against: pass --base REF (or a PR number), or --since REF", 1)
    base = git("merge-base", base_ref, "HEAD").strip() if base_ref else "-"
    changed = set(git("diff", "--name-only", "--no-renames", "-z", rev_range).split("\0")) - {""}
    kinds = {t: classify(t, top, cwd, changed) for t in targets}
    for target, kind in kinds.items():
        if kind == "commit":
            raise Fail(f"{target} is a bare commit: {COMMIT_REASON}")
        if kind == "branch" and resolve(branch_ref(target) or target, "the branch") != head:
            raise Fail(f"check out {target} first: the record describes HEAD, and {target} is not at HEAD")
        if kind == "other":
            raise Fail(f"unknown target {target!r}: not a PR number, a path or a branch")
    paths = [repo_path(t, top, cwd) for t, k in kinds.items() if k == "path"]
    paths += [repo_path(t, top, cwd) for t in explicit]
    if paths and len(paths) != len(targets) + len(explicit):
        raise Fail("mix of paths and other targets; pass file paths alone, or one PR number or branch", 2)
    rows = numstat(rev_range, paths)
    if not rows:
        raise Fail(f"nothing to review: no changed files in {rev_range}" + (" for those paths" if paths else ""))
    folder = Path(args.dir) if args.dir else None
    if folder is None:
        if args.change:
            live = Path("openspec/changes", args.change)
            archived = Path("openspec/changes/archive", args.change)
            change = (archived if not Path(top, live).is_dir() and Path(top, archived).is_dir() else live) / "reviews"
        else:
            change = infer_change_dir(Path(top))
        folder = change or Path("openspec/reviews")
    folder = Path(top, folder).resolve()
    if not folder.is_relative_to(top):
        raise Fail(f"the record folder {folder} is outside the repository")
    if args.change and not args.dir and not folder.parent.is_dir():
        raise Fail(f"unknown change {args.change!r}: no openspec/changes/{args.change} (or archive) folder")
    if not re.fullmatch(RECORD_DIR, folder.relative_to(top).as_posix()):
        raise Fail(
            "records go in openspec/reviews/, openspec/changes/<change>/reviews/ "
            "or openspec/changes/archive/<dated-change>/reviews/"
        )
    name = f"{today()}-{args.kind}-{head[:7]}"

    def publish(number: str) -> Path:
        """Write the record under a free name; the exclusive create never overwrites a record written meanwhile."""
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise Fail(f"cannot write the record in {folder}: {exc.strerror or type(exc).__name__}") from exc
        text = render(number)
        n = 1
        while True:
            dest = folder / (f"{name}.md" if n == 1 else f"{name}-{n}.md")
            try:
                with dest.open("x", encoding="utf-8") as fh:
                    fh.write(text)
            except FileExistsError:
                n += 1
                continue
            except OSError as exc:
                dest.unlink(missing_ok=True)
                raise Fail(f"cannot write {dest}: {exc.strerror or type(exc).__name__}") from exc
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
            return dest

    def render(number: str) -> str:
        values = {
            "kind": args.kind,
            "target": " ".join([*targets, *explicit]),
            "base": base,
            "head": head,
            "head7": head[:7],
            "since": since or "-",
            "round": number,
            "approved": args.user_ok.strip() if args.user_ok else "-",
            "date": today(),
            "diff_files": "\n".join(f"- {p} (+{a} -{d})" for p, a, d in rows),
        }
        text = TEMPLATE.read_text(encoding="utf-8")
        for key, value in values.items():
            text = text.replace("{{" + key + "}}", value)
        return text

    if args.kind == "code-review":
        dest = take_round(counter, top, branch, head, (args.user_ok or "").strip(), publish)
    else:
        dest = publish("-")
    print(dest.relative_to(top))
    return 0


def parse(text: str) -> tuple[dict[str, str], dict[str, list[str]]]:
    """The key: value lines before the first section, and the non-empty lines of each `## ` section."""
    fields: dict[str, str] = {}
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in COMMENT.sub("", text).splitlines():
        if line.startswith("## "):
            current = sections.setdefault(line[3:].strip(), [])
        elif current is not None:
            if line.strip():
                current.append(line.strip())
        elif match := FIELD.fullmatch(line.strip()):
            fields[match.group(1)] = match.group(2).strip()
    return fields, sections


def problems_of(text: str, label: str) -> list[str]:
    if not text.strip():
        return [f"{label} is empty"]
    found = []
    if PLACEHOLDER.search(COMMENT.sub("", text)):
        found.append("a template placeholder is left ({{...}})")
    fields, sections = parse(text)
    verdict = fields.get("Verdict", "")
    if verdict == "pending":
        found.append("verdict is pending: the review has not been filled in")
    elif verdict == "not-run":
        found.append("verdict is not-run: the review did not happen")
    elif verdict not in VERDICTS:
        found.append(f"verdict {verdict!r} is not pass or findings")
    if fields.get("Base") == "-" and fields.get("Since") == "-":
        found.append("Base and Since are both '-': the record names no diff it covered")
    number = fields.get("Round")
    if number is not None and number != "-":
        if not (number.isascii() and number.isdigit() and int(number) > 0):
            found.append(f"Round {number!r} is not - or a positive integer")
    for key in ("Head", "Base", "Since"):
        value = fields.get(key, "")
        if not SHA.fullmatch(value) and not (key != "Head" and value == "-"):
            found.append(f"{key} {value!r} is not a full 40-hex commit sha")
    target = fields.get("Target", "")
    if not target:
        found.append("Target line is missing")
    diff_paths = {m.group(1) for ln in sections.get("Diff files", []) if (m := DIFF_LINE.fullmatch(ln))}
    for token in target.split():
        if token not in diff_paths and bare_commit(token):
            found.append(f"target {token} is a bare commit: {COMMIT_REASON}")
    if verdict == "findings" and not any(ln.startswith("- ") for ln in sections.get("Findings", [])):
        found.append("verdict is findings but there is no finding bullet under Findings")
    reviewed = {ln[2:].strip() for ln in sections.get("Files reviewed", []) if ln.startswith("- ")}
    diff = [m.group(1) for ln in sections.get("Diff files", []) if (m := DIFF_LINE.fullmatch(ln))]
    if not diff:
        found.append("Diff files lists no file: an empty diff is nothing to review")
    missing = [p for p in diff if p not in reviewed]
    if missing:
        found.append(f"diff files not listed under Files reviewed: {', '.join(missing)}")
    return found


def cmd_check(args: argparse.Namespace) -> int:
    try:
        found = problems_of(Path(args.file).read_text(encoding="utf-8"), args.file)
    except OSError:
        found = [f"{args.file} is missing or unreadable"]
    except ValueError:
        found = [f"{args.file} is unreadable (not UTF-8 text)"]
    for line in found:
        print(f"problem: {line}")
    if not found:
        print(f"ok: {args.file}")
    return 1 if found else 0


def record_paths(head: str) -> list[str]:
    """The record files in `head`'s tree: openspec/reviews, openspec/changes/<change>/reviews and
    openspec/changes/archive/<dated-change>/reviews."""
    listed = git("ls-tree", "-r", "--name-only", "-z", head, "--", "openspec/reviews", "openspec/changes").split("\0")
    return sorted(p for p in listed if RECORD_PATH.fullmatch(p))


Record = tuple[str, str, str, str, list[str]]  # path, Head sha, Since sha or '-', Base sha or '-', Diff files


def committed_records(top: Path, head: str, *, worktree: bool) -> tuple[list[Record], list[str]]:
    """(path, Head sha, Diff files) of each checked code-review record committed in `head`, and notes on the others."""
    found: list[Record] = []
    notes: list[str] = []
    rels = record_paths(head)
    for rel in rels:
        name = Path(rel).name
        try:
            text = show_text(head, rel) or ""
        except ValueError:
            notes.append(f"skipped {name}: unreadable (not UTF-8 text)")
            continue
        fields, sections = parse(text)
        if fields.get("Kind") != "code-review":
            notes.append(f"skipped {name}: not a code-review record")
            continue
        if problems := problems_of(text, rel):
            notes.append(f"skipped {name}: fails check: {problems[0]}")
            continue
        try:
            rec_head = resolve(fields.get("Head", ""), "Head")
        except Fail:
            notes.append(f"skipped {name}: Head is not a commit in this clone")
            continue
        diff = [m.group(1) for ln in sections.get("Diff files", []) if (m := DIFF_LINE.fullmatch(ln))]
        bounds = {}
        for key in ("Since", "Base"):
            bounds[key] = fields.get(key, "-")
            if bounds[key] != "-":
                try:
                    bounds[key] = resolve(bounds[key], key)
                except Fail:
                    notes.append(f"skipped {name}: {key} is not a commit in this clone")
                    break
        else:
            found.append((rel, rec_head, bounds["Since"], bounds["Base"], diff))
    # a record not committed yet: only the checked-out HEAD has a working tree to look in
    for path in sorted(Path(top, "openspec").rglob("*.md")) if worktree else []:
        rel = path.relative_to(top).as_posix()
        if rel not in rels and RECORD_PATH.fullmatch(rel) and run("git", "cat-file", "-e", f"{head}:{rel}").returncode:
            notes.append(f"{path.name} is not committed in {head[:7]}: commit and push the record")
    return found, notes


def show_text(head: str, rel: str) -> str | None:
    """The file's text in `head`'s tree: None when it is not there, ValueError when it is not UTF-8."""
    try:
        cmd = ("git", "show", f"{head}:{rel}")
        out = subprocess.run(cmd, capture_output=True, check=False)  # noqa: S603 -- fixed argv, git
    except OSError as exc:
        raise Fail(f"cannot run git: {exc}", 2) from exc
    return out.stdout.decode("utf-8") if out.returncode == 0 else None


def is_record_file(head: str, path: str) -> bool:
    """A file `covers` does not ask a record for: a change's planning record (PLANNING_PATH), or a file in a record
    folder that is deleted at `head` or parses as a record naming a review kind."""
    if PLANNING_PATH.fullmatch(path):
        return True
    if not RECORD_PATH.fullmatch(path):
        return False
    try:
        text = show_text(head, path)
    except ValueError:
        return False
    return text is None or parse(text)[0].get("Kind") in KINDS


def cmd_covers(args: argparse.Namespace) -> int:
    top = Path(git("rev-parse", "--show-toplevel").strip()).resolve()
    os.chdir(top)  # git paths below are relative to the top, wherever the command ran
    head = resolve(args.head, "--head")
    base = resolve(args.base, "--base")
    merge_base = git("merge-base", base, head).strip()
    needed = [
        p
        for p in git("diff", "--name-only", "--no-renames", "-z", f"{merge_base}..{head}").split("\0")
        if p and not is_record_file(head, p)
    ]
    records, notes = committed_records(top, head, worktree=head == git("rev-parse", "HEAD").strip())
    own_cache: dict[tuple[str, str], list[str]] = {}

    def own_diff(path: str, commit: str) -> list[str]:
        """The PR's own diff of `path` at `commit` (against merge-base(base, commit)): hunks with their 3 context lines
        and no line numbers, plus the mode and binary lines. A base edit far from the PR's hunks is not a change of the
        PR; one within 3 lines of a hunk is, and needs a re-review."""
        if (path, commit) not in own_cache:
            mb = git("merge-base", base, commit).strip()
            diff = git("diff", "--no-renames", "--full-index", mb, commit, "--", path).splitlines()
            cut = next((i for i, ln in enumerate(diff) if ln.startswith("@@")), len(diff))
            # of the header keep what says the file's kind or mode changed (not the index line, which names blobs)
            header = [ln for ln in diff[:cut] if ln.startswith(HEADER_KEEP)]
            if any(ln.startswith("Binary files") for ln in header):  # its blob ids are the only sign of a new content
                header += [ln for ln in diff[:cut] if ln.startswith("index ")]
            own_cache[path, commit] = header + ["@@" if ln.startswith("@@") else ln for ln in diff[cut:]]
        return own_cache[path, commit]

    memo: dict[tuple[str, str], list[str] | None] = {}

    def covered(path: str, at: str) -> list[str] | None:
        """The records that cover `path` at commit `at`, or None. A record covers it when the path is in its Diff files,
        the PR's own diff of the path at its Head equals the one at `at` (a rebase gives new commit ids and keeps the
        diff), and whatever came before the record's Since (or, without one, its Base) is covered too."""
        key = (path, at)
        if key in memo:
            return memo[key]
        memo[key] = None  # a cycle covers nothing
        for rel, rec_head, since, rec_base, diff in records:
            if path not in diff:
                continue
            if rec_head != at and own_diff(path, rec_head) != own_diff(path, at):
                continue
            bound = since if since != "-" else rec_base
            if bound == "-" or not own_diff(path, bound):
                memo[key] = [rel]
                break
            earlier = covered(path, bound)
            if earlier is not None:
                memo[key] = [rel, *earlier]
                break
        return memo[key]

    since_copilot: set[str] = set()
    if args.copilot_reviewed:
        reviewed = resolve(args.copilot_reviewed, "--copilot-reviewed")
        if not git_ok("merge-base", "--is-ancestor", reviewed, head):
            what = f"--copilot-reviewed {args.copilot_reviewed!r} is not an ancestor of head {head[:7]} (rebased?)"
            raise Fail(what, 2)
        if git("rev-list", "--merges", f"{reviewed}..{head}").strip():
            raise Fail(
                f"--copilot-reviewed {args.copilot_reviewed!r}: a merge commit lies between it and head {head[:7]}", 2
            )
        since_copilot = {
            p for p in git("diff", "--name-only", "--no-renames", "-z", f"{reviewed}..{head}").split("\0") if p
        }
    used: list[str] = []
    uncovered = []
    exempt = []
    for path in needed:
        by = covered(path, head)
        if by is not None:
            used.extend(r for r in by if r not in used)
        elif path in since_copilot:
            exempt.append(path)
        else:
            uncovered.append(path)
    taken = (
        f"; taken as covered by the Copilot round (changed since {args.copilot_reviewed[:7]} in reply to its review): "
        f"{', '.join(exempt)}"
        if exempt
        else ""
    )
    if not uncovered:
        by_text = ", ".join(used) or ("no record" if exempt else "no record (nothing but review records changed)")
        print(f"covered by {by_text} (head {head[:7]}){taken}")
        return 0
    print(
        f"not covered: head {head[:7]} has files no checked code-review record reviewed: {', '.join(uncovered)}{taken}"
    )
    for note in notes:
        print(f"  {note}")
    return 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="review-record.py", description=__doc__.splitlines()[0] if __doc__ else "")
    sub = parser.add_subparsers(dest="cmd", required=True)
    new = sub.add_parser("new")
    new.add_argument("kind")
    new.add_argument("target", nargs="*")
    new.add_argument("--base")
    new.add_argument("--since")
    new.add_argument("--change")
    new.add_argument("--dir")
    new.add_argument("--user-ok")
    new.set_defaults(fn=cmd_new)
    check = sub.add_parser("check")
    check.add_argument("file")
    check.set_defaults(fn=cmd_check)
    covers = sub.add_parser("covers")
    covers.add_argument("--base", required=True)
    covers.add_argument("--head", default="HEAD")
    covers.add_argument("--copilot-reviewed")
    covers.set_defaults(fn=cmd_covers)
    rounds = sub.add_parser("rounds")
    rounds.add_argument("--branch")
    rounds.set_defaults(fn=cmd_rounds)
    explicit: list[str] = []
    if "--" in argv:  # everything after `--` is a path, existing or not (a deleted file)
        cut_at = argv.index("--")
        argv, explicit = argv[:cut_at], argv[cut_at + 1 :]
    args = parser.parse_args(argv)
    args.explicit_paths = explicit
    try:
        return args.fn(args)
    except Fail as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
