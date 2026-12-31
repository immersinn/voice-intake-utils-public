# SPDX-License-Identifier: AGPL-3.0-or-later
"""Flag Markdown and Mermaid patterns that break rendering in OpenSpec artifacts.

Usage: python3 -I check_md.py <file-or-directory> [...]
Prints one finding per line as path:line: message. Exits 1 if anything is found.
"""

import re
import sys
from pathlib import Path

BR = re.compile(r"<br\s*/?>")
PLACEHOLDER = re.compile(r"<(?!br\s*/?>)[A-Za-z_][\w-]*>")
NODE_LABEL = re.compile(r"\w+\[(?![\[(/\\\"])([^\]\"]*)\]")
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+\.)\s")
CODE_SPAN = re.compile(r"`[^`]*`")
INLINE_LINK = re.compile(r"\]\(\s*<?([^)\s>]*)")
# the destination only: a title or anything else after it does not matter (Copilot on PR 53)
REF_DEF = re.compile(r"^ {0,3}\[[^\]]+\]:\s*(?:<([^>]*)>|(\S+))")
FILE_AUTOLINK = re.compile(r"<(file:[^>\s]*)>", re.IGNORECASE)


def check_mermaid(lines, start, kind, findings, path):
    for offset, line in enumerate(lines):
        lineno = start + offset
        text = line.strip()
        if (
            kind == "sequenceDiagram"
            and ";" in text
            and ("->>" in text or "-->>" in text or text.lower().startswith("note "))
        ):
            findings.append(f"{path}:{lineno}: ';' in sequence message/note ends the line early")
        if PLACEHOLDER.search(text):
            findings.append(f"{path}:{lineno}: '<placeholder>' is stripped as HTML; use {{placeholder}}")
        if kind.startswith(("flowchart", "graph")):
            for label in NODE_LABEL.findall(text):
                if any(ch in BR.sub("", label) for ch in "()<>"):
                    findings.append(f"{path}:{lineno}: unquoted ( ) < > in node label; wrap the label in quotes")


def local_targets(line):
    """Link targets on a line that point at the local filesystem, ignoring inline code."""
    text = CODE_SPAN.sub("", line)
    targets = INLINE_LINK.findall(text) + FILE_AUTOLINK.findall(text)
    ref = REF_DEF.match(text)
    if ref:
        targets.append(ref.group(1) if ref.group(1) is not None else ref.group(2))  # `<>` is an empty destination
    return [t for t in dict.fromkeys(targets) if t.startswith(("/", "~/")) or t.lower().startswith("file:")]


def check_file(path):
    findings = []
    lines = path.read_text(encoding="utf-8").splitlines()
    in_fence = False
    fence_lang = ""
    block_start = 0
    block = []
    prev = ""
    for i, line in enumerate(lines, start=1):
        if line.lstrip().startswith("```"):
            if not in_fence:
                in_fence = True
                fence_lang = line.lstrip()[3:].strip()
                if not fence_lang:
                    findings.append(f"{path}:{i}: fenced code block has no language")
                block_start, block = i + 1, []
            else:
                if fence_lang == "mermaid" and block:
                    kind = block[0].strip().split()[0] if block[0].strip() else ""
                    check_mermaid(block, block_start, kind, findings, path)
                in_fence = False
            prev = line
            continue
        if in_fence:
            block.append(line)
            continue
        for target in local_targets(line):
            findings.append(f"{path}:{i}: link to local path '{target}' breaks off this machine; use a relative link")
        if line.lstrip().startswith("|"):
            for span in CODE_SPAN.findall(line):
                if "|" in span:
                    findings.append(f"{path}:{i}: '|' inside inline code splits the table cell")
        if (
            LIST_ITEM.match(line)
            and prev.strip()
            and not LIST_ITEM.match(prev)
            and not prev.startswith((" ", "\t", "#", "|", ">"))
        ):
            findings.append(f"{path}:{i}: list needs a blank line before it")
        prev = line
    return findings


def main(argv):
    if not argv:
        print(__doc__.strip())
        return 2
    findings = []
    for arg in argv:
        root = Path(arg)
        files = sorted(root.rglob("*.md")) if root.is_dir() else [root]
        for f in files:
            findings.extend(check_file(f))
    print("\n".join(findings) if findings else "No issues found.")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
