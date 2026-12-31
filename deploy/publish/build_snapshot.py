#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the public snapshot of one commit: the files deploy/publish/manifest.txt selects, checked for unsafe content.

Everything is read from the commit, never from the working tree. The build fails, listing every problem as
`path: rule` and leaving no output folder, when a pattern not marked `?` matches nothing or a selected file has a line
break in its name, is a symlink, submodule or `.env` file, is binary or not UTF-8, is over 1 MiB, holds a real user's
home path or an unknown email address, or links to a file that is not published (in archived changes such links are
only listed). The matched text is never printed: run logs are kept. Secrets are gitleaks' job, on the finished folder
(check-snapshot.sh).

Writes OUT/tree/ (the snapshot, plus the marker file .public-snapshot),
OUT/file-list.txt and OUT/not-published.txt. OUT must not exist yet.
Usage: python3 -I deploy/publish/build_snapshot.py OUT [--commit REV] [--repo DIR]
Exit 0 built, 1 refused, 2 usage or git error. Stdlib only.
"""

import argparse
import html
import posixpath
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

MANIFEST = "deploy/publish/manifest.txt"
MAX_BYTES = 1024 * 1024
# Written into every snapshot: tests that need a private file skip only where it exists (tests/public_snapshot.py).
MARKER = ".public-snapshot"
MARKER_TEXT = "A published snapshot of a private repository; see 'About the public copy' in README.md.\n"
# UAT files quote real notes. The manifest leaves their folder out; the first heading gives away one saved elsewhere.
BEFORE_HEADING = re.compile(r"\A(?:\ufeff|\s+|---\n.*?\n---\n|<!--.*?-->)+", re.DOTALL)
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]*(.*)$", re.MULTILINE)
# The other heading form: a paragraph underlined with === or ---.
UNDERLINED_UAT = re.compile(r"^ {0,3}UAT\b.*(?:\n[ \t]*\S.*)*?\n {0,3}(?:=+|-+)[ \t\r]*$", re.MULTILINE | re.IGNORECASE)
UAT_TEMPLATES = ".claude/"
ARCHIVE = "openspec/changes/archive/"
MARKDOWN = (".md", ".markdown", ".mdown", ".mkd")  # compared in lower case

# Invented users in tests and examples, and the dev container's user.
PLACEHOLDER_USERS = {"vscode", "user", "u", "elsewhere"}
HOME_PATH = re.compile(r"(?:/home/|/Users/|[A-Za-z]:\\{1,2}Users\\{1,2})(\w[\w.-]*)", re.IGNORECASE)
# The lookbehind tries each run of characters once: without it a long run (minified text) takes quadratic time.
EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+\-\[\]])[A-Za-z0-9._%+\-\[\]]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})"
)
# Reserved for documentation (RFC 2606), and addresses that reach nobody (git@github.com is the SSH remote).
EXAMPLE_DOMAIN = re.compile(r"(?:^|\.)(?:example\.(?:com|org|net)|example|test|invalid)$", re.IGNORECASE)
NO_REPLY = re.compile(r"^(?:no-?reply@.+|.+@users\.noreply\.github\.com|git@github\.com)$", re.IGNORECASE)
# Where the target of an inline or a reference link starts, and the escapes inside one.
LINK_START = re.compile(r"\]\(\s*|^ {0,3}\[(?:\\.|[^\]\\])+\]:\s*", re.MULTILINE)
BRACKETED = re.compile(r"<((?:\\.|[^<>\n\\])*)>")
ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")


class GitError(Exception):
    pass


def git(repo: Path, *args: str) -> bytes:
    done = subprocess.run(  # noqa: S603 -- fixed program, no shell
        ["git", "-C", str(repo), *args],  # noqa: S607 -- git from PATH, as everywhere in deploy/
        capture_output=True,
        check=False,
    )
    if done.returncode != 0:
        raise GitError(done.stderr.decode(errors="replace").strip())
    return done.stdout


def to_regex(pattern: str) -> re.Pattern[str]:
    """`**/` is any number of folders, `**` anything, `*` anything inside one folder; the rest is literal."""
    parts = re.split(r"(\*\*/|\*\*|\*)", pattern)
    glob = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}
    return re.compile("".join(glob.get(p, re.escape(p)) for p in parts), re.DOTALL)


def select(manifest: str, paths: list[str]) -> tuple[list[str], list[str]]:
    """(selected paths, problems) for the manifest's patterns; excludes win."""
    lines = [s for s in (line.strip() for line in manifest.splitlines()) if s and not s.startswith("#")]
    included: set[str] = set()
    excluded: set[str] = set()
    problems: list[str] = []
    for line in lines:
        if line.startswith("?!"):
            problems.append(f"{MANIFEST}: an exclude cannot be optional: {line}")
            continue
        optional = line.startswith("?")
        rule = to_regex(line[1:] if line[0] in "?!" else line)
        hits = {p for p in paths if rule.fullmatch(p)}
        if not hits and not optional:
            problems.append(f"{MANIFEST}: pattern matches no file: {line}")
        (excluded if line.startswith("!") else included).update(hits)
    return sorted(included - excluded), problems


def text_problems(text: str, allowed_emails: set[str]) -> list[str]:
    problems: list[str] = []
    if any(m.group(1).lower() not in PLACEHOLDER_USERS for m in HOME_PATH.finditer(text)):
        problems.append("home path of a real user")
    for m in EMAIL.finditer(text):
        address = m.group(0).lower().lstrip("-.+%[]")  # punctuation around it, as in `${4:-git@...}`
        if address not in allowed_emails and not NO_REPLY.match(address) and not EXAMPLE_DOMAIN.search(m.group(1)):
            problems.append("unknown email address")
            break
    return problems


def is_uat(text: str) -> bool:
    """The first heading after a byte order mark, front matter or comments starts with the word UAT."""
    body = BEFORE_HEADING.sub("", text)
    first = HEADING.search(body)
    if first is not None and re.match(r"UAT\b", first[1], re.IGNORECASE):
        return True
    return UNDERLINED_UAT.search(body[: first.start()] if first else body) is not None


def link_targets(text: str) -> list[str]:
    """Link targets as Markdown reads them: in angle brackets, or up to a space or unbalanced `)`. Escapes are resolved,
    fragment and query left out."""
    found: list[str] = []
    for m in LINK_START.finditer(text):
        start = end = m.end()
        if bracketed := BRACKETED.match(text, start):
            target = bracketed[1]
        else:
            depth = 0
            while end < len(text) and not text[end].isspace():
                if text[end] == "\\" and not text[end + 1 : end + 2].isspace():
                    end += 2
                    continue
                depth += {"(": 1, ")": -1}.get(text[end], 0)
                if depth < 0:
                    break
                end += 1
            target = text[start:end]
        found.append(unquote(html.unescape(ESCAPED.sub(r"\1", target)).split("#")[0].split("?")[0]))
    return found


def unpublished_links(path: str, text: str, all_paths: set[str], published: set[str]) -> list[str]:
    """Targets of relative links in a Markdown file that exist in the commit but not in the snapshot."""
    found: list[str] = []
    for target in link_targets(text):
        if not target or re.match(r"[a-z][a-z0-9+.-]*:", target, re.IGNORECASE):
            continue
        full = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
        folder = full + "/"
        in_commit = full in all_paths or any(p.startswith(folder) for p in all_paths)
        in_snapshot = full in published or any(p.startswith(folder) for p in published)
        if in_commit and not in_snapshot:
            found.append(full)
    return sorted(set(found))


def build(repo: Path, commit: str, out: Path) -> tuple[list[str], list[str]]:
    """(problems, notes). Writes the snapshot only when there are no problems."""
    sha = git(repo, "rev-parse", "--verify", "--end-of-options", f"{commit}^{{commit}}").decode().strip()
    entries: dict[str, tuple[str, str]] = {}  # path -> (mode, blob)
    for record in git(repo, "ls-tree", "-r", "-z", "--full-tree", sha).decode().split("\0"):
        if record:
            meta, path = record.split("\t", 1)
            mode, _, blob = meta.split(" ")
            entries[path] = (mode, blob)
    if MANIFEST not in entries:
        return [f"{MANIFEST}: not in the commit"], []
    if MARKER in entries:
        return [f"{MARKER}: in the commit; this is a snapshot already"], []

    def blob(path: str) -> bytes:
        return git(repo, "cat-file", "blob", entries[path][1])

    paths = sorted(entries)
    selected, problems = select(blob(MANIFEST).decode(), paths)
    published = set(selected)
    notice = blob("NOTICE").decode() if "NOTICE" in entries else ""
    allowed = {m.group(0).lower() for m in EMAIL.finditer(notice)}
    notes: list[str] = []
    contents: dict[str, bytes] = {}
    for path in selected:
        if not path.isprintable():  # file-list.txt has one name per line, and the second secrets scan goes by it
            problems.append(f"{path!r}: line break or control character in the name")
            continue
        mode = entries[path][0]
        if mode not in ("100644", "100755"):
            problems.append(f"{path}: {'symlink' if mode == '120000' else 'submodule'}")
            continue
        if re.fullmatch(r"\.env(?:\..+)?", posixpath.basename(path)) and posixpath.basename(path) != ".env.example":
            problems.append(f"{path}: env file")
        data = contents[path] = blob(path)
        if len(data) > MAX_BYTES:
            problems.append(f"{path}: larger than 1 MiB")
        try:
            text = data.decode()
        except UnicodeDecodeError:
            text = "\0"
        if "\0" in text:
            problems.append(f"{path}: binary content")
            continue
        problems += [f"{path}: {p}" for p in text_problems(text, allowed)]
        markdown = path.lower().endswith(MARKDOWN)
        if markdown and not path.startswith(UAT_TEMPLATES) and is_uat(text):
            problems.append(f"{path}: UAT file under a name the manifest does not exclude")
        if markdown:
            links = [f"{path}: links to unpublished {t}" for t in unpublished_links(path, text, set(paths), published)]
            (notes if path.startswith(ARCHIVE) else problems).extend(links)
    if problems:
        return problems, notes

    tree = out / "tree"
    for path, data in contents.items():
        dest = tree / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(0o755 if entries[path][0] == "100755" else 0o644)
    (tree / MARKER).write_text(MARKER_TEXT)
    (out / "file-list.txt").write_text("".join(f"{p}\n" for p in selected))
    (out / "not-published.txt").write_text("".join(f"{p}\n" for p in paths if p not in published))
    return [], notes


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    if args.out.exists():
        print(f"build_snapshot: {args.out} already exists", file=sys.stderr)
        return 2
    try:
        problems, notes = build(args.repo, args.commit, args.out)
    except GitError as err:
        print(f"build_snapshot: git failed: {err}", file=sys.stderr)
        return 2
    for note in notes:
        print(f"note: {note}")
    for problem in problems:
        print(problem)
    if problems:
        print(f"build_snapshot: refused, {len(problems)} problem(s)", file=sys.stderr)
        return 1
    count = len((args.out / "file-list.txt").read_text().splitlines())
    left_out = len((args.out / "not-published.txt").read_text().splitlines())
    print(f"build_snapshot: {count} files in {args.out / 'tree'}, {left_out} not published")
    return 0


if __name__ == "__main__":
    sys.exit(main())
