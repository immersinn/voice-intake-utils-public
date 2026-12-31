# SPDX-License-Identifier: AGPL-3.0-or-later
"""Digest Claude Code session transcripts for a process retrospective (skill phase-work-retro).

Usage: python3 -I transcript-digest.py <command> [--dir DIR] [--since ISO] [--until ISO] [--session ID ...]
                                         [--max-chars N] [--context] [--skills-dir DIR]

Commands:
  sessions  one line per session: id, title, first and last timestamp, branches, prompts, interruptions, rejections
  prompts   what the user typed, in order, with markers for interruptions (!! interrupted), rejected tool calls
            (!! rejected <tool>) and denied permissions (!! denied <tool>); system reminders and tool output are dropped
  fixes     the "Errors and fixes" section of every compaction summary (the agent's own record of what went wrong)
  agents    sub-agents per session: model, agent type and description, with counts per model
  skills    per skill: times invoked (Skill tool, or typed as /<skill> or /opsx:<x>), times its SKILL.md was named in a
            tool call, sessions, last use; main sessions only;
            one line per project skill in --skills-dir (default .claude/skills), then other skills seen

--dir defaults to the transcript folder Claude Code keeps for the current working directory
(~/.claude/projects/<path with every non-alphanumeric character replaced by '-'>). --since and --until compare against
the entries' UTC timestamps (a date such as 2026-11-21 works). Only what the user typed and the agent's own messages
and summaries are printed: tool results, file contents and command output never are, so no recording or transcript
text leaves the file.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
CAVEAT = re.compile(r"<local-command-caveat>.*?</local-command-caveat>", re.S)
STDOUT = re.compile(r"<local-command-stdout>.*?</local-command-stdout>", re.S)
COMMAND_NAME = re.compile(r"<command-name>(.*?)</command-name>", re.S)
COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
COMMAND_TAGS = re.compile(r"<command-(name|message|args)>.*?</command-\1>", re.S)
INJECTED = ("<task-notification>", "<cross-session-message", "<teammate-message")
# A skill name, so globs and placeholders in commands (`skills/*/SKILL.md`, `skills/<name>/SKILL.md`) do not count.
SKILL_PATH = re.compile(r"\.claude/skills/([A-Za-z0-9][A-Za-z0-9_.:-]*)/SKILL\.md")
SECTION = re.compile(r"^\s*\d+\.\s+(.+?):?\s*$")
REJECTED = ("doesn't want to proceed", "user rejected", "rejected this", "was rejected by the user")
DENIED = ("permission to use", "has been denied", "denied by", "not allowed by")


def default_dir(cwd: Path) -> Path:
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(cwd))


def local_time(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ts


def entries(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                yield entry


def blocks(entry: dict) -> list:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return content if isinstance(content, list) else []


def block_text(block: dict) -> str:
    value = block.get("text") if block.get("type") == "text" else block.get("content")
    if isinstance(value, list):
        return " ".join(str(part.get("text", "")) for part in value if isinstance(part, dict))
    return str(value or "")


def typed_text(entry: dict) -> str | None:
    """What the user typed in this entry, or None for tool results, reminders and other injected entries."""
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isCompactSummary") or entry.get("isSidechain"):
        return None
    texts = [block_text(b) for b in blocks(entry) if isinstance(b, dict) and b.get("type") == "text"]
    if not texts:
        return None
    text = STDOUT.sub("", CAVEAT.sub("", REMINDER.sub("", "\n".join(texts))))
    name = COMMAND_NAME.search(text)
    if name:
        args = COMMAND_ARGS.search(text)
        rest = COMMAND_TAGS.sub("", text).strip()
        command = f"{name.group(1).strip()} {args.group(1).strip() if args else ''}".strip()
        text = command + (f"\n{rest}" if rest else "")
    text = text.strip()
    if not text or text.startswith(INJECTED):
        return None
    return text


@dataclass
class Event:
    ts: str
    branch: str
    kind: str  # prompt | interrupted | rejected | denied
    text: str
    before: str = ""  # the agent's last text message before a prompt (what the user was answering)


@dataclass
class Session:
    path: Path
    sid: str
    title: str = ""
    first: str = ""
    last: str = ""
    branches: list[str] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    tool_errors: int = 0
    summaries: list[tuple[str, str]] = field(default_factory=list)
    skill_uses: list[tuple[str, str, str]] = field(default_factory=list)  # (timestamp, skill, invoked | read)

    def count(self, kind: str) -> int:
        return sum(1 for e in self.events if e.kind == kind)


def in_window(ts: str, since: str | None, until: str | None) -> bool:
    return bool(ts) and (not since or ts >= since) and (not until or ts < until)


def skill_uses(ts: str, entry: dict) -> list[tuple[str, str, str]]:
    found = []
    for b in blocks(entry):
        if not isinstance(b, dict) or b.get("type") != "tool_use":
            continue
        tool_input = b.get("input") if isinstance(b.get("input"), dict) else {}
        if b.get("name") == "Skill" and tool_input.get("skill"):
            found.append((ts, str(tool_input["skill"]).removeprefix("/"), "invoked"))
        found += [(ts, name, "read") for name in sorted(set(SKILL_PATH.findall(json.dumps(tool_input))))]
    return found


def typed_skill(text: str) -> str | None:
    """The slash command the user typed in this text (`/spec-review`, `/opsx:apply`), without the slash."""
    match = COMMAND_NAME.search(text)
    return match.group(1).strip().removeprefix("/") if match else None


def resolve_typed(name: str, project: list[str]) -> str | None:
    """A typed command as a project skill: the skill itself, or `opsx:<x>` as the one `openspec-<x>...` skill."""
    if name in project:
        return name
    if name.startswith("opsx:"):
        found = [p for p in project if p.startswith("openspec-" + name.removeprefix("opsx:"))]
        return found[0] if len(found) == 1 else None
    return None  # a built-in command (/effort, /upgrade) or anything else typed: not counted


def skills_table(sessions: list[Session], skills_dir: Path) -> list[str]:
    project = sorted(p.parent.name for p in skills_dir.glob("*/SKILL.md"))
    stats: dict[str, dict] = {}
    for s in sessions:
        for ts, name, kind in s.skill_uses:
            if kind == "typed":
                resolved = resolve_typed(name, project)
                if resolved is None:
                    continue
                name, kind = resolved, "invoked"
            row = stats.setdefault(name, {"invoked": 0, "read": 0, "sessions": set(), "last": ""})
            row[kind] += 1
            row["sessions"].add(s.sid)
            row["last"] = max(row["last"], ts)
    names = project + sorted(n for n in stats if n not in project)
    rows = [("skill", "invoked", "read", "sessions", "last")]
    for name in names:
        row = stats.get(name, {"invoked": 0, "read": 0, "sessions": set(), "last": ""})
        label = name if name in project else f"{name} (not a project skill)"
        rows.append(
            (
                label,
                str(row["invoked"]),
                str(row["read"]),
                str(len(row["sessions"])),
                local_time(row["last"]) if row["last"] else "-",
            )
        )
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    return ["  ".join(c.ljust(w) for c, w in zip(r[:4], widths, strict=True)) + "  " + r[4] for r in rows]


def read_session(path: Path, since: str | None, until: str | None) -> Session:
    session = Session(path=path, sid=path.stem)
    tool_names: dict[str, str] = {}
    last_reply = ""
    for entry in entries(path):
        if entry.get("type") == "custom-title" and entry.get("customTitle"):
            session.title = str(entry["customTitle"])
        ts = str(entry.get("timestamp") or "")
        if entry.get("type") == "assistant" and not entry.get("isSidechain"):
            for b in blocks(entry):
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    tool_names[str(b.get("id"))] = str(b.get("name"))
                elif isinstance(b, dict) and b.get("type") == "text" and str(b.get("text") or "").strip():
                    last_reply = str(b["text"])
        if not in_window(ts, since, until) or entry.get("isSidechain"):
            continue
        session.first = session.first or ts
        session.last = ts
        branch = str(entry.get("gitBranch") or "")
        if branch and branch not in session.branches:
            session.branches.append(branch)
        if entry.get("type") == "assistant":
            session.skill_uses += skill_uses(ts, entry)
        elif entry.get("type") == "user" and not entry.get("isMeta"):
            typed = [
                typed_skill(block_text(b)) for b in blocks(entry) if isinstance(b, dict) and b.get("type") == "text"
            ]
            session.skill_uses += [(ts, name, "typed") for name in typed if name]
        if entry.get("isCompactSummary"):
            session.summaries.append((ts, "\n".join(block_text(b) for b in blocks(entry) if isinstance(b, dict))))
            continue
        for b in blocks(entry) if entry.get("type") == "user" else []:
            if not isinstance(b, dict) or b.get("type") != "tool_result" or not b.get("is_error"):
                continue
            session.tool_errors += 1
            low = block_text(b).lower()
            tool = tool_names.get(str(b.get("tool_use_id")), "?")
            if any(marker in low for marker in REJECTED):
                session.events.append(Event(ts, branch, "rejected", tool))
            elif any(marker in low for marker in DENIED):
                session.events.append(Event(ts, branch, "denied", tool))
        text = typed_text(entry)
        if text is None:
            continue
        if text.startswith("[Request interrupted by user"):
            session.events.append(Event(ts, branch, "interrupted", ""))
        else:
            session.events.append(Event(ts, branch, "prompt", text, last_reply))
    return session


def errors_section(summary: str) -> str:
    lines, keep = [], False
    for line in summary.splitlines():
        heading = SECTION.match(line)
        if heading and not line.startswith((" ", "\t")):
            keep = heading.group(1).lower().startswith("errors and fixes")
            continue
        if keep:
            lines.append(line)
    return "\n".join(lines).strip()


def shorten(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def subagents(session_dir: Path, since: str | None, until: str | None) -> list[dict]:
    found = []
    for meta_path in sorted(session_dir.glob("subagents/*.meta.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except OSError, json.JSONDecodeError:
            continue
        transcript = meta_path.with_name(meta_path.name.removesuffix(".meta.json") + ".jsonl")
        stamps = (
            (str(e["timestamp"]) for e in entries(transcript) if e.get("timestamp"))
            if transcript.exists()
            else iter(())
        )
        first = next(stamps, "")
        if first and not in_window(first, since, until):
            continue
        found.append({**meta, "first": first})
    return sorted(found, key=lambda a: a["first"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["sessions", "prompts", "fixes", "agents", "skills"])
    parser.add_argument("--dir", type=Path, default=None)
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--session", action="append", default=[], help="session id or prefix (repeatable)")
    parser.add_argument("--skills-dir", type=Path, default=Path(".claude/skills"))
    parser.add_argument("--max-chars", type=int, default=600)
    parser.add_argument("--context", action="store_true", help="prompts: show the agent message each prompt answered")
    args = parser.parse_args(argv)

    folder = args.dir or default_dir(Path.cwd())
    paths = sorted(folder.glob("*.jsonl"))
    if args.session:
        paths = [p for p in paths if any(p.stem.startswith(s) for s in args.session)]
    if not paths:
        print(f"no transcripts in {folder}", file=sys.stderr)
        return 1
    sessions = [s for s in (read_session(p, args.since, args.until) for p in paths) if s.first]
    sessions.sort(key=lambda s: s.first)

    if args.command == "skills":
        print("\n".join(skills_table(sessions, args.skills_dir)))
        return 0

    for s in sessions:
        head = f"{s.sid[:8]}  {s.title or '-'}  {local_time(s.first)} .. {local_time(s.last)}"
        if args.command == "sessions":
            print(
                f"{head}  prompts={s.count('prompt')} interrupted={s.count('interrupted')} "
                f"rejected={s.count('rejected')} denied={s.count('denied')} tool_errors={s.tool_errors} "
                f"compactions={len(s.summaries)}  branches: {', '.join(s.branches) or '-'}"
            )
        elif args.command == "prompts":
            print(f"== {head}")
            for e in s.events:
                body = shorten(e.text, args.max_chars) if e.kind == "prompt" else f"!! {e.kind} {e.text}".rstrip()
                if args.context and e.kind == "prompt" and e.before:
                    print(f"    agent: {shorten(e.before, args.max_chars)}")
                print(f"[{local_time(e.ts)}] {body}")
        elif args.command == "fixes":
            for ts, summary in s.summaries:
                print(f"== {s.sid[:8]} {s.title or '-'} compaction at {local_time(ts)}")
                print(errors_section(summary) or "(no errors-and-fixes section)")
        else:
            agents = subagents(folder / s.sid, args.since, args.until)
            models = Counter(str(a.get("model") or "inherit") for a in agents)
            print(f"== {head}  sub-agents={len(agents)}  " + " ".join(f"{m}={n}" for m, n in sorted(models.items())))
            for a in agents:
                model = a.get("model") or "inherit"
                print(f"  [{local_time(a['first'])}] {model} {a.get('agentType')}: {a.get('description')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
