# SPDX-License-Identifier: AGPL-3.0-or-later
"""Structural check for sub-agents that fill fields in a structured file (round 6 F4).

The orchestrator's brief carries lines, one per line, anywhere in the prompt:
  Form file: <path>        the file the agent fills
  Form pristine: <path>    the untouched copy
  Form field: <regex>      repeatable; a line matching it is a field line (content not compared)
  Text-free: <glob>        repeatable; files whose text must not appear in the agent's report

Modes: `check FILE PRISTINE --field RE ...`, `text-free --glob G ... [--report FILE]`,
`subagent-stop` (SubagentStop hook) and `post-agent` (PostToolUse on Agent|Task).
Output never contains the text of a line, only counts, line numbers and kinds.
The stop hook blocks only on content it compared (lines, fields, quoted protected text). Whatever prevents the
comparison (a file missing, unreadable, outside the project, or the Form file being the pristine copy) is never a
block: it is said as "DID NOT RUN", and the orchestrator checks the work.
"""

import argparse
import contextlib
import errno
import glob
import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

MAX_LISTED = 20
MAX_FILE_BYTES = 20_000_000
MAX_GRAMS = 2_000_000
MAX_PATTERN = 200
LABELS = {"unfilled": "no field filled (line {n})", "nofield": "no field line matched"}
# The template values of the brief.md addendum; only these exact values are placeholders (others are real regexes).
PLACEHOLDERS = frozenset(
    {
        "<path>",
        "<regex of the lines whose values are yours to fill>",
        "<glob of files whose text must not appear in your report>",
    }
)
WORD = re.compile(r"[^\W_]+")
LINE_KEYS = {
    "file": re.compile(r"^\s*(?:[-*]\s*)?Form file:\s*(.+?)\s*$", re.M),
    "pristine": re.compile(r"^\s*(?:[-*]\s*)?Form pristine:\s*(.+?)\s*$", re.M),
    "field": re.compile(r"^\s*(?:[-*]\s*)?Form field:\s*(.+?)\s*$", re.M),
    "textfree": re.compile(r"^\s*(?:[-*]\s*)?Text-free:\s*(.+?)\s*$", re.M),
}


class NotRun(Exception):
    """The check could not run; the message is the reason (never protected text)."""


def project_roots(cwd: Path) -> list[Path]:
    """The project dir (or cwd), every worktree of its repository, and the cwd's toplevel."""
    base = Path(os.environ.get("CLAUDE_PROJECT_DIR") or cwd).resolve()
    roots = [base]
    for where in (base, cwd.resolve()):
        for args in (("worktree", "list", "--porcelain"), ("rev-parse", "--show-toplevel")):
            try:
                p = subprocess.run(  # noqa: S603 -- fixed git argv, no shell
                    ["git", *args],  # noqa: S607 -- fixed git argv, no shell
                    cwd=where,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
            except OSError, subprocess.SubprocessError:
                continue
            for line in p.stdout.splitlines() if p.returncode == 0 else []:
                name = line.removeprefix("worktree ") if args[0] == "worktree" else line
                if args[0] != "worktree" or line.startswith("worktree "):
                    roots.append(Path(name).resolve())
    return list(dict.fromkeys(roots))


def lazy_roots(cwd: Path) -> Callable[[], list[Path]]:
    """`project_roots(cwd)`, computed at most once, and only if some part asks for it."""
    cache: list[list[Path]] = []

    def get() -> list[Path]:
        if not cache:
            cache.append(project_roots(cwd))
        return cache[0]

    return get


def confine(path: Path, roots: list[Path]) -> Path:
    resolved = path.resolve()
    if not any(resolved.is_relative_to(r) for r in roots):
        raise NotRun("a path is outside the project root")
    return resolved


def _clean(value: str) -> str:
    return value.strip().strip("`")


def _values(key: str, prompt: str) -> list[str]:
    """The values of a brief line type; a `<placeholder>` value (a template left in a brief) is ignored."""
    return [v for v in (_clean(m) for m in LINE_KEYS[key].findall(prompt)) if v and v not in PLACEHOLDERS]


def _sole_none(values: list[str]) -> str:
    """ "none" when every value is `none`, "mixed" when some are and some are not, else ""."""
    nones = [v for v in values if v.lower() == "none"]
    return "" if not nones else "none" if len(nones) == len(values) else "mixed"


def parse_message(message: str) -> dict | None:
    """The Form and Text-free lines of one message; None when it has none.

    A Form block starts only with a `Form file` or `Form pristine` line (`Form field` alone makes an invalid block).
    `none` is understood only for `Form file` (withdraws the form) and `Text-free` (clears the list), and only as the
    sole value of that kind in the message; mixed with real values the message is invalid.
    """
    files, pristines = _values("file", message), _values("pristine", message)
    fields, textfree = _values("field", message), _values("textfree", message)
    if not (files or pristines or fields or textfree):
        return None
    info: dict = {"form": False, "withdraw": False, "file": None, "pristine": None, "fields": [], "invalid": None}
    info.update(textfree=None, tf_invalid=None)
    if files or pristines or fields:
        info["form"] = True
        kind = _sole_none(files)
        if kind == "none":
            info["withdraw"] = True
        elif kind == "mixed":
            info["invalid"] = "Form file: none mixed with other values"
        else:
            info.update(file=files[0] if files else None, pristine=pristines[0] if pristines else None, fields=fields)
            info["invalid"] = (
                "Form field without Form file or Form pristine"
                if not (files or pristines)
                else "Form file missing"
                if not files
                else "Form pristine missing"
                if not pristines
                else "no Form field line"
                if not fields
                else None
            )
    if textfree:
        kind = _sole_none(textfree)
        info["textfree"] = [] if kind == "none" else [v for v in textfree if v.lower() != "none"]
        if kind == "mixed":
            info["tf_invalid"] = "Text-free: none mixed with other values"
    return info


def merge_messages(messages: list[str]) -> dict | None:
    """The brief of a run of messages in order, one parser for the launch prompt and the transcript alike.

    A message with a Form block replaces the whole form (file, pristine, fields); a message with Text-free lines
    replaces the Text-free list; a message with neither changes nothing.
    `form_invalid` disables the structural check only
    and `tf_invalid` the Text-free check only; `invalid` joins both reasons.
    """
    form: dict = {"file": None, "pristine": None, "fields": [], "textfree": []}
    form_invalid = tf_invalid = None
    seen = False
    for message in messages:
        info = parse_message(message)
        if info is None:
            continue
        seen = True
        if info["form"]:
            form.update(file=info["file"], pristine=info["pristine"], fields=info["fields"])
            form_invalid = info["invalid"]
        if info["textfree"] is not None:
            form["textfree"] = info["textfree"]
            tf_invalid = info["tf_invalid"]
    form.update(form_invalid=form_invalid, tf_invalid=tf_invalid)
    form["invalid"] = "; ".join(r for r in (form_invalid, tf_invalid) if r) or None
    if not seen or not (form["file"] or form["pristine"] or form["textfree"] or form["invalid"]):
        return None
    return form


def _structural(form: dict) -> bool:
    return bool(form["file"] and form["pristine"])


def _lines(path: Path) -> list[str]:
    text = path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
    return text.removesuffix("\n").split("\n")


def _eol(path: Path) -> tuple[bool, bool]:
    """(ends with a newline, uses CRLF) of the raw bytes."""
    raw = path.read_bytes()
    return raw.endswith(b"\n"), b"\r\n" in raw


def check(file: Path, pristine: Path, fields: list[str]) -> list[tuple[int, str]]:
    if any(len(f) > MAX_PATTERN for f in fields):
        raise NotRun(f"a Form field pattern is over {MAX_PATTERN} characters")
    regs = [re.compile(f) for f in fields]
    new, old = _lines(file), _lines(pristine)
    if len(new) != len(old):
        return [(min(len(new), len(old)) + 1, "count")]
    problems: list[tuple[int, str]] = []
    field_lines: list[int] = []
    for i, (n, o) in enumerate(zip(new, old, strict=True), start=1):
        idx = next((k for k, r in enumerate(regs) if r.search(o)), None)
        if idx is not None:
            field_lines.append(i)
        if idx is None:
            if n != o:
                problems.append((i, "changed"))
        elif not regs[idx].search(n):
            problems.append((i, "field-moved"))
    if not field_lines:
        problems.append((1, "nofield"))
    elif all(new[i - 1] == old[i - 1] for i in field_lines):
        problems.append((field_lines[0], "unfilled"))
    if _eol(file) != _eol(pristine):
        problems.append((len(new), "eol"))
    return problems


def describe(problems: list[tuple[int, str]]) -> str:
    shown = ", ".join(LABELS.get(kind, f"line {n} {kind}").format(n=n) for n, kind in problems[:MAX_LISTED])
    extra = len(problems) - MAX_LISTED
    return shown + (f" (+{extra} more)" if extra > 0 else "")


def _strings(value: object, skip_type: bool = False) -> list[str]:
    """String values of JSON data; `skip_type` drops "type" keys (tool-response block labels, not text)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() if not (skip_type and k == "type") for s in _strings(v, skip_type)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v, skip_type)]
    return []


def _file_texts(path: Path) -> list[str]:
    """Strings of a JSON document or of JSONL records; any other file is one text, line breaks read as spaces.
    A file over MAX_FILE_BYTES raises NotRun: a partial read would let a quote of its unread part pass."""
    with path.open("rb") as fh:
        data = fh.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise NotRun(f"{path.name} is larger than {MAX_FILE_BYTES} bytes")
    raw = data.decode("utf-8", errors="replace")
    try:
        return _strings(json.loads(raw))
    except ValueError:
        pass
    texts: list[str] = []
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    try:
        for line in lines:
            texts.extend(_strings(json.loads(line)))
    except ValueError:
        return [" ".join(raw.splitlines())]
    return texts


def _grams(text: str) -> list[tuple[str, ...]]:
    words = WORD.findall(text.lower())
    return [tuple(words[i : i + 5]) for i in range(len(words) - 4)]


def text_free_count(globs: list[str], report: str, cwd: Path, root: list[Path] | None = None) -> int:
    """Word 5-grams of the report found in the protected files. Protected text over MAX_GRAMS raises NotRun: a
    partial comparison would let a quote of the skipped text pass."""
    protected: set[tuple[str, ...]] = set()
    for pattern in globs:
        pat = pattern if Path(pattern).is_absolute() else str(cwd / pattern)
        for name in sorted(glob.glob(pat, recursive=True, include_hidden=True)):
            path = Path(name)
            if root is not None:
                path = confine(path, root)
            if not path.is_file():
                continue
            for text in _file_texts(path):
                protected.update(_grams(text))
                if len(protected) > MAX_GRAMS:
                    raise NotRun(f"the protected text has more than {MAX_GRAMS} word sequences")
    return sum(1 for g in _grams(report) if g in protected)


def user_messages(transcript: Path) -> list[str]:
    """The text of every user message of a JSONL transcript, in order."""
    out: list[str] = []
    for line in transcript.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        msg = entry.get("message") if isinstance(entry.get("message"), dict) else entry
        if (entry.get("type") != "user" and msg.get("role") != "user") or entry.get("isMeta") is True:
            continue
        content = msg.get("content")
        if isinstance(content, str):
            out.append(content)
        elif isinstance(content, list):
            out.append("\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"))
    return out


def brief_form(transcript: Path) -> dict | None:
    """The brief of a transcript: its user messages merged in order (isMeta entries are skipped)."""
    return merge_messages(user_messages(transcript))


def _resolve(cwd: Path, name: str) -> Path:
    p = Path(name)
    return p if p.is_absolute() else cwd / p


def _how_to_check(form: dict) -> str:
    fields = [x for f in form["fields"] for x in ("--field", f)]
    return shlex.join(
        ["python3", "-I", ".claude/hooks/form_check.py", "check", form["file"], form["pristine"], *fields]
    )


def _emit(obj: dict) -> None:
    print(json.dumps(obj))


def _response_text(response: object) -> str:
    return "\n".join(_strings(response, skip_type=True))


MAX_TRIES = 3


def _counter(data: dict, create: bool = False) -> Path | None:
    """The attempt counter, in a private folder of this user: 0700, owned by us and not a symlink, so another local user
    cannot plant a link there; the counter itself is written without following links (security review, round 6).
    The folder is made only when `create`; without it a missing folder gives None (an agent without a form never
    makes it, and there is nothing to read). An existing folder is always checked first."""
    folder = Path(tempfile.gettempdir()) / f"form_check_{os.getuid()}"
    key = f"{data.get('session_id')}|{data.get('agent_id') or data.get('agent_transcript_path')}"
    path = folder / hashlib.sha256(key.encode()).hexdigest()[:16]
    if not folder.is_symlink() and not folder.exists():
        if not create:
            return None
        folder.mkdir(mode=0o700, exist_ok=True)
    st = folder.lstat()
    if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
        print(f"form_check: refusing the counter folder {folder}: a link or not ours", file=sys.stderr)
        raise OSError(f"unsafe counter folder {folder}")
    if st.st_mode & 0o077:
        folder.chmod(0o700)
    return path


def _stable(path: Path) -> str:
    """The path with its folders resolved but not the last name: swapping a link there keeps the identity."""
    return str(path.parent.resolve() / path.name)


def _form_key(form: dict, cwd: Path) -> str:
    """The form's identity for the retry counter: each path with its folders resolved and the last name kept (a
    link swapped in for the file is the same form), then the field patterns in brief order."""
    parts = []
    for k in ("file", "pristine"):
        try:
            parts.append(_stable(_resolve(cwd, form[k])) if form[k] else "")
        except ValueError, OSError:
            parts.append(str(form[k]))  # unresolvable (a NUL, a loop): the raw spelling
    return "|".join(parts) + "\x1f" + "\x1f".join(form["fields"])  # the fields too: new fields, new count


def _tries(counter: Path, form_key: str) -> int:
    """The tries made on this form; a counter written for another form counts as none."""
    try:
        fd = os.open(counter, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return 0
    with os.fdopen(fd) as fh:
        stored, _, count = fh.read().rpartition("\n")
    if stored != form_key:  # the counter of another form (a replaced or withdrawn one): gone
        counter.unlink(missing_ok=True)
        return 0
    return int(count) if count.isdigit() else 0


def _write_tries(counter: Path, form_key: str, tries: int) -> None:
    fd = os.open(counter, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(f"{form_key}\n{tries}")


def subagent_stop(data: dict) -> None:
    cwd = Path(data.get("cwd") or ".")
    form = brief_form(Path(data["agent_transcript_path"]))
    counter = _counter(data)  # does not make the folder; None when there is none
    if form is None:
        if counter:
            counter.unlink(missing_ok=True)  # no form (withdrawn): a later one starts at try 1
        return
    roots = lazy_roots(cwd)  # at most once per call, and only if a part needs it
    pl = plan(form, cwd, roots, files=True)
    notes = _notes(
        pl, hint="" if form["form_invalid"] else f"; {pl['hint'][0]}"
    )  # a part that cannot run is said, never a block
    form_key = _form_key(form, cwd)
    tries = _tries(counter, form_key) if counter else 0
    report = str(data.get("last_assistant_message") or "")
    problems, quoted = "", 0
    if pl["structural"][0] == RUN:
        try:
            problems = describe(
                check(
                    confine(_resolve(cwd, form["file"]), roots()),
                    confine(_resolve(cwd, form["pristine"]), roots()),
                    form["fields"],
                )
            )
        except Exception as exc:  # noqa: BLE001 -- say so, whatever the reason
            notes.append(f"form check DID NOT RUN: {_reason(exc, form, cwd)}; check the agent's work yourself")
    if pl["textfree"][0] == RUN:
        try:
            quoted = text_free_count(form["textfree"], report, cwd, roots())
        except Exception as exc:  # noqa: BLE001 -- say so, whatever the reason
            notes.append(f"text-free check DID NOT RUN: {_reason(exc)}")
    note = {"systemMessage": "; ".join(notes)} if notes else {}
    if not (problems or quoted):  # a clean check ends the counter; a part that did not run leaves it alone
        if counter and not notes:  # every planned part ran and passed
            counter.unlink(missing_ok=True)
        if note:
            _emit(note)
        return
    if tries >= MAX_TRIES:  # retries are used up: no more blocks, and the counter stays until the form changes
        still = " and ".join(n for n, bad in (("form check", problems), ("text-free check", quoted)) if bad)
        notes.append(f"{still} still failing (retries used up); check the agent's work yourself")
        _emit({"systemMessage": "; ".join(notes)})
        return
    reasons = []
    if problems:
        reasons.append(
            f"form check failed: {problems}; restore any changed non-field line from the pristine copy, and fill "
            "the fields, using Edit, changing only field values"
        )
    if quoted:
        reasons.append(f"report quotes {quoted} word sequences from protected text; rewrite it without quoting")
    tries += 1
    counter = _counter(data, create=True)
    if counter:
        _write_tries(counter, form_key, tries)
    ending = f"try {tries} of {MAX_TRIES}"
    if tries == MAX_TRIES:
        ending += ": this is the last try; you may stop after it and the orchestrator's check catches the rest"
    _emit({"decision": "block", "reason": f"{'; '.join(reasons)} ({ending})", **note})


ACK = re.compile(r"async agent launched|running in the background", re.I)


RUN, OFF, NOTRUN = "run", "off", "notrun"


def _file_problem(name: str, exc: OSError | None = None) -> str:
    """One wording for a file problem: gone, not permitted, or (any other OSError) the error type with the file."""
    if exc is None or isinstance(exc, FileNotFoundError | NotADirectoryError):
        return f"{name} does not exist"
    if isinstance(exc, PermissionError):
        return f"{name} is not readable"
    if exc.errno == errno.ELOOP:
        return f"{name} is a link loop"
    return f"{name}: {type(exc).__name__}"


def _not_a_file(path: Path, name: str) -> str:
    """ "" for a regular file; else why it is not one: gone, a directory or the like, or unreadable."""
    try:
        if stat.S_ISREG(path.stat().st_mode):
            return ""
    except OSError as exc:
        return _file_problem(name, exc)
    return f"{name} is not a file"


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError, ValueError:
        return False


class FilesNotRun(NotRun):
    """A file-level reason: a file missing, unreadable, outside the project, or the same file as the other.

    "Same" is by spelling or by link.

    `by_hand_ok` is False when running the check by hand would be pointless or unsafe (outside, the same file);
    `fix_brief` says the brief may be to blame, whether or not the agent has finished.
    """

    def __init__(self, message: str, by_hand_ok: bool = True, fix_brief: bool = False) -> None:
        super().__init__(message)
        self.by_hand_ok = by_hand_ok
        self.fix_brief = fix_brief


def validate_form(form: dict, cwd: Path, roots: Callable[[], list[Path]], files: bool) -> None:
    """Raise NotRun when the structural part cannot be checked (`files`: also look at the files).

    The hook blocks only on content it compared; whatever prevents the comparison (a file missing, unreadable, not
    a file, outside the project, or the Form file being the pristine copy) is a NotRun, never a block.
    """
    if any(len(f) > MAX_PATTERN for f in form["fields"]):
        raise NotRun(f"a Form field pattern is over {MAX_PATTERN} characters")
    try:
        for f in form["fields"]:
            re.compile(f)
    except re.error as exc:
        raise NotRun("a Form field pattern is not a valid regex") from exc
    if not form["fields"]:
        raise NotRun("no Form field line")
    if not files:  # an isolated agent: its files live elsewhere and nothing is compared here
        return
    raw = [_resolve(cwd, form[k]) for k in ("file", "pristine")]
    try:
        resolved_same = raw[0].resolve() == raw[1].resolve()
    except ValueError, OSError:  # either does not resolve: the spellings are all there is
        resolved_same = os.path.normpath(raw[0]) == os.path.normpath(raw[1])
    if resolved_same or _same_file(raw[0], raw[1]):  # spelled, linked or hard-linked: Edit would write into it
        raise FilesNotRun("Form file and Form pristine are the same file", by_hand_ok=False, fix_brief=True)
    problems = []
    outside = False
    pristine_lines: list[str] = []
    for key in ("file", "pristine"):  # both are said, neither hides the other
        name = form[key]
        try:
            path = confine(raw[0 if key == "file" else 1], roots())
        except NotRun:
            problems.append(f"{name} is outside the project root")
            outside = True
            continue
        problem = _not_a_file(path, name)
        if not problem:
            try:
                if key == "file":
                    with path.open("rb"):
                        pass
                else:
                    pristine_lines = _lines(path)
            except OSError as exc:
                problem = _file_problem(name, exc)
        if problem:
            problems.append(problem)
    if problems:
        raise FilesNotRun("; ".join(problems), by_hand_ok=not outside)
    for f in form["fields"]:
        if not any(re.search(f, line) for line in pristine_lines):
            raise NotRun("a Form field pattern matches no pristine line")


def _reason(exc: Exception, form: dict | None = None, cwd: Path | None = None) -> str:
    """Why a check did not run: a NotRun says so; an OSError names its file (in the brief's spelling when it is
    one of the brief's files); anything else its type."""
    if isinstance(exc, NotRun):
        return str(exc)
    if isinstance(exc, OSError) and exc.filename:
        name = str(exc.filename)
        for key in ("file", "pristine") if form and cwd else ():
            with contextlib.suppress(ValueError, OSError):
                if form[key] and Path(name).resolve() == _resolve(cwd, form[key]).resolve():
                    name = form[key]
        return _file_problem(name, exc)
    return type(exc).__name__


def plan(
    form: dict, cwd: Path, roots: Callable[[], list[Path]], *, files: bool, launch: bool = False
) -> dict[str, tuple[str, str]]:
    """The status of each part, once per call: ("run" | "off" | "notrun", reason).

    A part the brief spoils (`form_invalid`, `tf_invalid`) is not run and its files are never looked at; the other
    part is judged on its own. `files=False` (an isolated agent) skips the Form file checks: they live elsewhere.
    """
    by_hand, hint = "yes", "check the agent's work yourself"
    if form["form_invalid"]:
        structural = (NOTRUN, f"form brief INVALID: {form['form_invalid']}")
    elif not _structural(form):
        structural = (OFF, "")
    else:
        try:
            validate_form(form, cwd, roots, files)
            structural = (RUN, "")
        except FilesNotRun as exc:  # a brief fault only at launch; later the files are what they are
            structural = (NOTRUN, f"form brief INVALID: {exc}" if launch else str(exc))
            by_hand = "yes" if exc.by_hand_ok else "no"
            if exc.fix_brief:
                hint = "fix the brief or " + hint
        except Exception as exc:  # noqa: BLE001 -- any failure is that part's, and is said
            structural = (NOTRUN, f"form brief INVALID: {_reason(exc)}")
    if form["tf_invalid"]:
        textfree = (NOTRUN, form["tf_invalid"])
    elif not form["textfree"]:
        textfree = (OFF, "")
    else:
        try:
            validate_textfree(form, cwd, roots)
            textfree = (RUN, "")
        except Exception as exc:  # noqa: BLE001 -- any failure is that part's, and is said
            textfree = (NOTRUN, _reason(exc))
    return {"structural": structural, "textfree": textfree, "by_hand": (by_hand, ""), "hint": (hint, "")}


def _notes(pl: dict[str, tuple[str, str]], *, hint: str = "") -> list[str]:
    """One "<part> check DID NOT RUN: <reason>" note per part that cannot run (`hint` ends the form's note)."""
    out = []
    if pl["structural"][0] == NOTRUN:
        out.append(f"form check DID NOT RUN: {pl['structural'][1]}{hint}")
    if pl["textfree"][0] == NOTRUN:
        out.append(f"text-free check DID NOT RUN: {pl['textfree'][1]}")
    return out


def validate_textfree(form: dict, cwd: Path, roots: Callable[[], list[Path]]) -> None:
    """Raise NotRun when a Text-free glob matches no file or reaches outside the project roots."""
    for pattern in form["textfree"]:
        matches = glob.glob(str(_resolve(cwd, pattern)), recursive=True, include_hidden=True)
        for m in matches:
            confine(Path(m), roots())
        if not any(Path(m).is_file() for m in matches):
            raise NotRun("a Text-free glob matches no file")


def _is_launch(tool_input: dict, response: object) -> bool:
    """A launch: run_in_background, or an acknowledgement in the status field or the first line only."""
    if tool_input.get("run_in_background"):
        return True
    if isinstance(response, dict) and "async" in str(response.get("status", "")).lower():
        return True
    lines = _response_text(response).strip().splitlines()
    return bool(lines and ACK.search(lines[0]))


def _unchanged(form: dict, cwd: Path) -> bool:
    try:
        return _resolve(cwd, form["file"]).read_bytes() == _resolve(cwd, form["pristine"]).read_bytes()
    except OSError:
        return False


def _context(msg: str) -> None:
    _emit({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}})


def _count(form: dict, response: object, cwd: Path, roots: Callable[[], list[Path]]) -> int:
    return text_free_count(form["textfree"], _response_text(response), cwd, roots())


def _form_failed(form: dict, problem: str, quote_note: str, *, pristine: bool = True) -> str:
    bad = "; ".join(x for x in (problem, quote_note) if x)
    rerun = " and re-run it from the pristine copy (round 6 F4)" if pristine else ""
    return f"form check FAILED for {form['file']}: {bad}; reject this agent's work{rerun}"


def post_agent(data: dict) -> None:
    tool_input = data.get("tool_input") or {}
    form = merge_messages([str(tool_input.get("prompt") or "")])  # the same parser as the stop hook
    if form is None:
        return
    cwd = Path(data.get("cwd") or ".")
    response = data.get("tool_response")
    launch = _is_launch(tool_input, response)
    isolation = tool_input.get("isolation")
    roots = lazy_roots(cwd)  # at most once per call, and only if a part needs it
    pl = plan(
        form, cwd, roots, files=not isolation, launch=launch
    )  # the plan is made once; what follows only renders it
    structural, textfree = pl["structural"][0], pl["textfree"][0]
    notes = _notes(pl)
    lead = [notes.pop(0)] if structural == NOTRUN else []  # the form note comes first, the rest after the result
    out: list[str] = []
    tail: list[str] = []
    quoted = 0
    if textfree == RUN and not launch:
        try:
            quoted = _count(form, response, cwd, roots)
        except Exception as exc:  # noqa: BLE001 -- say so, whatever the reason
            notes.append(f"text-free check DID NOT RUN: {_reason(exc)}")
    quote_note = f"the report quotes {quoted} word sequences from protected text" if quoted else ""
    quote_failed = (
        f"text-free check FAILED: {quote_note}; reject this agent's work and re-run it from the pristine copy "
        "(round 6 F4)"
        if quoted
        else ""
    )
    fix_said = False
    if structural == RUN and isolation:
        where = (
            "must run on the agent's pushed branch"
            if isolation == "remote"
            else "could not run here: the agent works in an isolated worktree"
        )
        out.append(f"form check {where}. When it reports, run this there: {_how_to_check(form)}")
        out += [quote_failed] if quoted else []
    elif structural == RUN and launch:
        out.append(
            f"form check armed for {form['file']}: when the agent's notification arrives, run "
            f"{_how_to_check(form)} before accepting its work (round 6 F4)"
        )
    elif structural == RUN and _unchanged(form, cwd):
        out.append(
            f"form {form['file']} unchanged: if the agent is still running, run {_how_to_check(form)} when it "
            "reports; if it has finished, it filled nothing: reject its work"
        )
        out += [quote_failed] if quoted else []
    elif structural == RUN:
        try:
            problems = describe(check(_resolve(cwd, form["file"]), _resolve(cwd, form["pristine"]), form["fields"]))
        except Exception as exc:  # noqa: BLE001 -- say so, whatever the reason
            lead.append(f"form check DID NOT RUN: {_reason(exc, form, cwd)}")  # the reason first, then what to do
            out.append(f"check the file yourself with {_how_to_check(form)}")
            out += [quote_failed] if quoted else []  # the Text-free part ran on its own
        else:
            bad = [x for x in (problems, quote_note) if x]
            if bad:
                out.append(
                    f"form check FAILED for {form['file']}: {'; '.join(bad)}; reject this agent's work and re-run "
                    "it from the pristine copy (round 6 F4)"
                )
            else:
                out.append(f"form check ok: {form['file']}")
    else:
        if structural == NOTRUN and not launch:
            complete = form["file"] and form["pristine"] and form["fields"]
            fix_said = not complete or pl["hint"][0].startswith("fix the brief")
            exist = (
                complete
                and pl["by_hand"][0] == "yes"
                and all(_resolve(cwd, form[k]).is_file() for k in ("file", "pristine"))
            )
            out.append(
                f"check the file by hand with {_how_to_check(form)}"
                if exist
                else pl["hint"][0]
                if complete
                else "fix the brief"
            )
            out += [quote_failed] if quoted else []  # the Text-free part ran on its own
        if structural == OFF and textfree == RUN:
            if launch:
                out.append("text-free check armed: the stop hook blocks a report that quotes the protected files")
            elif quoted:
                out.append(quote_failed)
    if textfree == NOTRUN and not launch and not fix_said:  # a bad Text-free brief: said once, whatever the form did
        tail.append("fix the brief")
    if launch and (structural == NOTRUN or textfree == NOTRUN):
        notes.append("fix the brief and relaunch")
    if message := "; ".join([*lead, *out, *notes, *tail]):
        _context(message)


def cli(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("file")
    c.add_argument("pristine")
    c.add_argument("--field", action="append", default=[])
    t = sub.add_parser("text-free")
    t.add_argument("--glob", action="append", default=[], required=True)
    t.add_argument("--report", default="-")
    ns = ap.parse_args(argv)
    if ns.cmd == "check":
        try:
            problems = check(Path(ns.file), Path(ns.pristine), ns.field)
        except (re.error, NotRun) as exc:
            print(f"form check could not run: {exc}")
            return 2
        print(describe(problems) if problems else "ok")
        return 1 if problems else 0
    report = sys.stdin.read() if ns.report == "-" else Path(ns.report).read_text(encoding="utf-8")
    try:
        print(text_free_count(ns.glob, report, Path.cwd()))
    except NotRun as exc:
        print(f"text-free check could not run: {exc}")
        return 2
    return 0


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode in ("subagent-stop", "post-agent"):
        with contextlib.suppress(Exception):  # hooks fail open
            data = json.load(sys.stdin)
            (subagent_stop if mode == "subagent-stop" else post_agent)(data)
        return 0
    return cli(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
