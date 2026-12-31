# SPDX-License-Identifier: AGPL-3.0-or-later
"""Transcript endpoints and the transcripts list on the recording detail."""

import json
from pathlib import Path

import pytest
from db_helpers import make_job, make_recording, make_transcript
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from voiceintake.config import Settings
from voiceintake.db.enums import JobKind, JobStatus, TranscriptStatus

MISSING = "00000000-0000-0000-0000-000000000000"
SEGMENTS = [{"start": 0.0, "end": 2.5, "text": "hello", "words": []}, {"start": 3.0, "end": 4.0, "text": "world"}]


def _files(settings: Settings, name: str = "t", sidecar: str | None = None) -> tuple[str, str]:
    root = Path(settings.TRANSCRIPTS_DIR)
    root.mkdir(exist_ok=True)
    md, js = root / f"{name}.md", root / f"{name}.json"
    md.write_text("---\nengine: x\n---\n[00:00] hello\n", encoding="utf-8")
    js.write_text(sidecar if sidecar is not None else json.dumps({"segments": SEGMENTS}), encoding="utf-8")
    return str(md), str(js)


def test_detail_with_segments(client: TestClient, session: Session, settings: Settings) -> None:
    md, js = _files(settings)
    rec = make_recording(session, duration_s=75.0)
    t = make_transcript(
        session, rec, TranscriptStatus.done, engine="parakeet", model_name="tdt", model_version="v3",
        language="en", processing_s=3.0, rtf=0.04, md_path=md, json_path=js, trace_id="abc",
    )  # fmt: skip
    session.commit()
    r = client.get(f"/api/transcripts/{t.id}")
    assert r.status_code == 200
    body = r.json()
    assert body["recording_id"] == str(rec.id)
    assert (body["engine"], body["model_version"], body["rtf"], body["duration_s"]) == ("parakeet", "v3", 0.04, 75.0)
    assert body["segments"] == [
        {"start": 0.0, "end": 2.5, "text": "hello"},
        {"start": 3.0, "end": 4.0, "text": "world"},
    ]
    md_r = client.get(f"/api/transcripts/{t.id}/markdown")
    assert md_r.status_code == 200
    assert md_r.headers["content-type"] == "text/markdown; charset=utf-8"
    assert "[00:00] hello" in md_r.text


def test_detail_degrades_without_sidecar(client: TestClient, session: Session, settings: Settings) -> None:
    md, js = _files(settings, "bad", sidecar="{not json")
    rec = make_recording(session)
    corrupt = make_transcript(session, rec, TranscriptStatus.done, md_path=md, json_path=js)
    wrong = make_transcript(session, rec, TranscriptStatus.superseded, md_path=md, json_path="no/such.json")
    shape = _files(settings, "shape", sidecar=json.dumps({"segments": [{"start": "x"}]}))
    odd = make_transcript(session, rec, TranscriptStatus.failed, json_path=shape[1], error_code="transcribe_error")
    outside = Path(settings.TRANSCRIPTS_DIR).parent / "o.json"
    outside.write_text(json.dumps({"segments": SEGMENTS}))
    esc = make_transcript(session, rec, TranscriptStatus.superseded, json_path=str(outside), md_path=str(outside))
    session.commit()
    for t in (corrupt, wrong, odd, esc):
        r = client.get(f"/api/transcripts/{t.id}")
        assert r.status_code == 200
        assert r.json()["segments"] == []
    assert client.get(f"/api/transcripts/{esc.id}/markdown").status_code == 404
    assert client.get(f"/api/transcripts/{odd.id}/markdown").status_code == 404
    assert client.get(f"/api/transcripts/{wrong.id}").json()["json_path"] == "no/such.json"


def test_done_with_invalid_shape_gives_no_segments(client: TestClient, session: Session, settings: Settings) -> None:
    _, js = _files(settings, "shape2", sidecar=json.dumps({"segments": [{"start": "x"}]}))
    rec = make_recording(session)
    t = make_transcript(session, rec, TranscriptStatus.done, json_path=js)
    gone = make_transcript(session, make_recording(session), TranscriptStatus.done, json_path="transcriptions/x.json")
    session.commit()
    assert client.get(f"/api/transcripts/{t.id}").json()["segments"] == []
    assert client.get(f"/api/transcripts/{gone.id}").json()["segments"] == []


def test_not_found(client: TestClient) -> None:
    for suffix in ("", "/markdown"):
        r = client.get(f"/api/transcripts/{MISSING}{suffix}")
        assert r.status_code == 404
        assert r.json()["code"] == "not_found"
    assert client.get("/api/transcripts/not-a-uuid").status_code == 422


def test_recording_detail_lists_transcripts_newest_first(client: TestClient, session: Session) -> None:
    rec = make_recording(session)
    make_transcript(session, rec, TranscriptStatus.superseded, version=1, engine="whisper", model_name="small.en")
    make_transcript(session, rec, TranscriptStatus.done, version=2, engine="parakeet", rtf=0.1, language="en")
    session.commit()
    items = client.get(f"/api/recordings/{rec.id}").json()["transcripts"]
    assert [(i["version"], i["status"]) for i in items] == [(2, "done"), (1, "superseded")]
    assert items[0]["engine"] == "parakeet"
    assert items[1]["model_name"] == "small.en"


def test_retry_failed_transcribe(client: TestClient, session: Session) -> None:
    rec = make_recording(session)
    make_job(session, rec, JobKind.transcribe, JobStatus.failed, attempts=3, error_code="transcribe_error")
    session.commit()
    r = client.post(f"/api/recordings/{rec.id}/retry", json={"stage": "transcribe"})
    assert r.status_code == 200
    assert (r.json()["kind"], r.json()["status"]) == ("transcribe", "queued")
    assert client.get(f"/api/recordings/{rec.id}").json()["pipeline_stage"] == "transcribing"


def test_unreadable_sidecar_log_does_not_quote_transcript_text(
    client: TestClient, session: Session, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    private = "my private dictated sentence"
    bad = json.dumps({"segments": [{"start": "not-a-number", "end": 1.0, "text": private}]})
    md, js = _files(settings, "leaky", sidecar=bad)
    rec = make_recording(session)
    t = make_transcript(session, rec, TranscriptStatus.done, md_path=md, json_path=js)
    session.commit()
    with caplog.at_level("WARNING"):
        r = client.get(f"/api/transcripts/{t.id}")
    assert r.status_code == 200 and r.json()["segments"] == []
    warned = [rec_ for rec_ in caplog.records if "sidecar unreadable" in rec_.getMessage()]
    assert warned
    for record in warned:
        assert record.exc_info is None
        assert private not in record.getMessage()
        assert "ValidationError" in record.getMessage()
