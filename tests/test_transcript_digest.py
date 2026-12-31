# SPDX-License-Identifier: AGPL-3.0-or-later
"""The phase-work-retro transcript digest prints what the user typed and the agent's summaries, never tool output."""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".claude/skills/phase-work-retro/scripts/transcript-digest.py"
MARKER = "TOOL-OUTPUT-MUST-NOT-PRINT"
SUMMARY = "1. Intent:\n   x\n4. Errors and fixes:\n   - **Flake:** fixed.\n5. Next:\n   y"


def user(ts: str, content, **extra) -> dict:
    return {"type": "user", "timestamp": ts, "gitBranch": "phase/x/1", "message": {"content": content}, **extra}


def result(tool_use_id: str, content: str, error: bool = True) -> dict:
    return {"type": "tool_result", "tool_use_id": tool_use_id, "is_error": error, "content": content}


def assistant(ts: str, *parts: dict) -> dict:
    return {"type": "assistant", "timestamp": ts, "message": {"content": list(parts)}}


def write_session(folder: Path, sid: str, rows: list[dict]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "custom-title", "customTitle": "m9-work", "sessionId": sid})]
    lines += [json.dumps(row) for row in rows]
    lines.append("not json")
    (folder / f"{sid}.jsonl").write_text("\n".join(lines) + "\n")


def digest(folder: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        [sys.executable, "-I", str(SCRIPT), *args, "--dir", str(folder)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def sample(folder: Path) -> None:
    write_session(
        folder,
        "aaaa1111-0000",
        [
            user("2026-11-01T10:00:00Z", "<system-reminder>injected</system-reminder>start M9 please"),
            user("2026-11-01T10:00:01Z", "meta", isMeta=True),
            assistant(
                "2026-11-01T10:01:00Z",
                {"type": "text", "text": "PR 9 is green."},
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "git push --force"}},
                {"type": "tool_use", "id": "t2", "name": "AskUserQuestion", "input": {}},
            ),
            user(
                "2026-11-01T10:02:00Z",
                [
                    result("t1", "Permission was denied by X"),
                    result("t2", "The user doesn't want to proceed"),
                    result("t3", MARKER, error=False),
                ],
            ),
            user("2026-11-01T10:03:00Z", "<task-notification><summary>done</summary></task-notification>"),
            user(
                "2026-11-01T10:04:00Z",
                "<command-name>/effort</command-name>\n<command-message>effort</command-message>\n<command-args>high</command-args>",
            ),
            user("2026-11-01T10:05:00Z", "[Request interrupted by user]"),
            user(
                "2026-11-01T11:00:00Z",
                [{"type": "text", "text": SUMMARY}],
                isCompactSummary=True,
            ),
            user("2026-11-02T09:00:00Z", "which files wait on me?"),
        ],
    )
    agents = folder / "aaaa1111-0000" / "subagents"
    agents.mkdir(parents=True)
    meta = {"agentType": "script-runner", "description": "CI", "model": "haiku"}
    (agents / "agent-1.meta.json").write_text(json.dumps(meta))
    (agents / "agent-1.jsonl").write_text(json.dumps({"timestamp": "2026-11-01T10:30:00Z"}) + "\n")


def test_prompts_keep_typed_text_and_markers_but_no_tool_output(tmp_path: Path):
    sample(tmp_path)
    out = digest(tmp_path, "prompts", "--context")
    assert "start M9 please" in out
    assert "injected" not in out and "meta" not in out.split("\n", 1)[1]
    assert "task-notification" not in out
    assert "/effort high" in out
    assert "!! denied Bash" in out and "!! rejected AskUserQuestion" in out and "!! interrupted" in out
    assert "agent: PR 9 is green." in out
    assert MARKER not in out
    assert "Errors and fixes" not in out


def test_since_limits_the_window(tmp_path: Path):
    sample(tmp_path)
    out = digest(tmp_path, "prompts", "--since", "2026-11-02")
    assert "which files wait on me?" in out
    assert "start M9 please" not in out


def test_sessions_counts(tmp_path: Path):
    sample(tmp_path)
    out = digest(tmp_path, "sessions")
    assert "aaaa1111  m9-work" in out
    assert "prompts=3 interrupted=1 rejected=1 denied=1 tool_errors=2 compactions=1" in out
    assert "branches: phase/x/1" in out


def test_fixes_prints_only_the_errors_section(tmp_path: Path):
    sample(tmp_path)
    out = digest(tmp_path, "fixes")
    assert "**Flake:** fixed." in out
    assert "Intent" not in out and "Next" not in out


def test_agents_lists_model_and_type(tmp_path: Path):
    sample(tmp_path)
    out = digest(tmp_path, "agents")
    assert "sub-agents=1  haiku=1" in out
    assert "haiku script-runner: CI" in out


def test_empty_folder_fails(tmp_path: Path):
    result = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        [sys.executable, "-I", str(SCRIPT), "sessions", "--dir", str(tmp_path)], capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "no transcripts" in result.stderr


def tool_use(name: str, **tool_input) -> dict:
    return {"type": "tool_use", "id": "u", "name": name, "input": tool_input}


def skills_sample(folder: Path) -> Path:
    write_session(
        folder,
        "bbbb2222-0000",
        [
            assistant("2026-11-01T10:00:00Z", tool_use("Skill", skill="/github-pr")),
            assistant("2026-11-01T10:01:00Z", tool_use("Skill", skill="cowork:plug")),
            assistant("2026-11-01T10:02:00Z", tool_use("Read", file_path="/r/.claude/skills/github-pr/SKILL.md")),
            user("2026-11-01T10:03:00Z", "<command-name>/opsx:apply</command-name>\n<command-args>x</command-args>"),
            user("2026-11-01T10:03:30Z", "<command-name>/effort</command-name>"),
            user("2026-11-01T10:04:00Z", "<command-name>/test-planning</command-name>", isMeta=True),
            assistant("2026-11-02T09:00:00Z", tool_use("Bash", command="cat .claude/skills/docker-stack/SKILL.md")),
            assistant(
                "2026-11-02T09:00:30Z",
                tool_use("Bash", command="ls .claude/skills/*/SKILL.md .claude/skills/<name>/SKILL.md"),
            ),
            assistant("2026-11-02T09:01:00Z", tool_use("Skill", skill="github-pr")) | {"isSidechain": True},
        ],
    )
    skills = folder / "skills-dir"
    for name in ("docker-stack", "github-pr", "openspec-apply-change", "test-planning"):
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text("x")
    return skills


def skill_lines(folder: Path, skills: Path, *args: str) -> dict[str, list[str]]:
    out = digest(folder, "skills", "--skills-dir", str(skills), *args)
    return {line.split("  ")[0].strip(): re.split(r"\s{2,}", line.strip()) for line in out.splitlines()}


def test_skills_counts_main_session_only(tmp_path: Path):
    skills = skills_sample(tmp_path)
    rows = skill_lines(tmp_path, skills)
    assert rows["skill"][:2] == ["skill", "invoked"]
    assert rows["github-pr"][1:4] == ["1", "1", "1"]
    assert rows["docker-stack"][1:4] == ["0", "1", "1"]
    assert rows["test-planning"][1:] == ["0", "0", "0", "-"]
    assert rows["cowork:plug (not a project skill)"][1:4] == ["1", "0", "1"]
    assert rows["openspec-apply-change"][1:4] == ["1", "0", "1"]  # typed as /opsx:apply
    assert list(rows)[1:5] == ["docker-stack", "github-pr", "openspec-apply-change", "test-planning"]
    assert len(rows) == 6  # header, four project skills, cowork:plug: no rows for a glob or a placeholder


def test_skills_since_window(tmp_path: Path):
    skills = skills_sample(tmp_path)
    rows = skill_lines(tmp_path, skills, "--since", "2026-11-02")
    assert rows["github-pr"][1:] == ["0", "0", "0", "-"]
    assert rows["docker-stack"][1:4] == ["0", "1", "1"]
    assert "cowork:plug (not a project skill)" not in rows
