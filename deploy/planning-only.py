# SPDX-License-Identifier: AGPL-3.0-or-later
"""Decide whether a pull request changes only planning files, so CI can skip its build and test jobs (user, 2026-11-23).

Usage: git diff --no-renames --name-only BASE...HEAD | python3 -I deploy/planning-only.py
Prints `true` when every path is a planning file, else `false` (also for an empty list). Exit 0 either way.

Planning files (`openspec/WORKFLOW.md`, "Plans reach `main`"):
- `openspec/changes/<change>/...` ending in `.md`, and `openspec/changes/<change>/.openspec.yaml`, outside the archive;
- `openspec/backlog.md`;
- `questions/<name>.md` and `questions/retros/<name>.md` (the process retros; nothing deeper).

Anything else means a full CI run: an archived change, `openspec/specs/`, any other file type under a change folder (a
script placed there must not skip the tests), a path in another case. Pass `--no-renames` to `git diff` so a file moved
out of the code into a planning folder lists its old path too.
"""

from __future__ import annotations

import re
import sys

PLANNING = (
    re.compile(r"openspec/changes/(?!archive/)[A-Za-z0-9][A-Za-z0-9._-]*/(?:[^/]+/)*[^/]+\.md"),
    re.compile(r"openspec/changes/(?!archive/)[A-Za-z0-9][A-Za-z0-9._-]*/\.openspec\.yaml"),
    re.compile(r"openspec/backlog\.md"),
    re.compile(r"questions/(?:retros/)?[^/]+\.md"),
)


def planning_only(paths: list[str]) -> bool:
    paths = [p for p in (line.strip() for line in paths) if p]
    return bool(paths) and all(any(rule.fullmatch(p) for rule in PLANNING) for p in paths)


def main() -> int:
    print("true" if planning_only(sys.stdin.read().splitlines()) else "false")
    return 0


if __name__ == "__main__":
    sys.exit(main())
