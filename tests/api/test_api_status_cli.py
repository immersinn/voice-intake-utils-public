# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi status` agrees with `GET /api/stats` (task 5.2)."""

import re

import pytest
from db_helpers import make_job, make_recording
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from voiceintake.cli import app
from voiceintake.config import Settings, get_settings
from voiceintake.db.enums import JobKind, JobStatus


def _parse(output: str) -> dict[str, dict[str, int]]:
    sections: dict[str, dict[str, int]] = {}
    current = ""
    for line in output.splitlines():
        if m := re.fullmatch(r"  (\S+)\s+(\d+)", line):
            sections[current][m.group(1)] = int(m.group(2))
        elif not line.startswith(" ") and not line.startswith("Active"):
            current = line
            sections[current] = {}
    return sections


def test_status_matches_stats(client: TestClient, session: Session, settings: Settings) -> None:
    ok = make_recording(session, archive_path="A/x")
    bad = make_recording(session, original_name="bad.mp3")
    make_job(session, bad, JobKind.transcribe, JobStatus.failed, error_code="decode_error", last_error="unreadable")
    make_job(session, ok, JobKind.tag, JobStatus.queued)
    make_recording(session, archive_error="x")
    session.commit()
    result = CliRunner().invoke(app, ["status"])
    assert result.exit_code == 0, result.output
    stats = client.get("/api/stats").json()
    sections = _parse(result.output)
    assert sections["Pipeline stages"] == stats["pipeline_stages"]
    assert sections["Transfer states"] == stats["transfer_states"]
    assert sections["Error codes"] == stats["error_codes"]
    assert sections["Pending suggestions"] == stats["buckets"]
    assert f"Active jobs: {stats['active_jobs']}" in result.output
    assert re.search(r"bad\.mp3\s+decode_error\s+unreadable", result.output)


def test_status_empty(client: TestClient, session: Session, settings: Settings) -> None:
    result = CliRunner().invoke(app, ["status"])
    assert result.exit_code == 0
    assert "Error codes\n  (none)" in result.output
    assert "Failed recordings\n  (none)" in result.output


def test_status_database_down(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x:y@127.0.0.1:1/z")
    get_settings.cache_clear()
    result = CliRunner().invoke(app, ["status"])
    get_settings.cache_clear()
    assert result.exit_code == 1
    assert "database unavailable" in result.output
