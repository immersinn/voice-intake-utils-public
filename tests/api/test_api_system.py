# SPDX-License-Identifier: AGPL-3.0-or-later
"""health, config, stats, errors, OpenAPI."""

import json
import logging
import runpy
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from db_helpers import make_job, make_recording
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from voiceintake.api.app import create_app
from voiceintake.config import Settings
from voiceintake.db.enums import JobKind, JobStatus, PipelineStage, SttState, TransferState
from voiceintake.db.models import WorkerStatus
from voiceintake.telemetry import reset_telemetry_for_tests
from voiceintake.worker.status import WORKER_ROW_ID, WORKER_STALE_AFTER_S

HEALTH_LOGGER = "voiceintake.api.routers.system"

EXPECTED_PATHS = {
    "/api/health",
    "/api/config",
    "/api/stats",
    "/api/recordings",
    "/api/recordings/{recording_id}",
    "/api/recordings/{recording_id}/audio",
    "/api/recordings/{recording_id}/retry",
    "/api/recordings/{recording_id}/undiscard",
    "/api/transcripts/{transcript_id}",
    "/api/transcripts/{transcript_id}/markdown",
    "/api/transfers",
    "/api/transfers/{run_id}",
    "/api/review/summary",
    "/api/review/items",
    "/api/review/items/{suggestion_id}",
    "/api/review/items/{suggestion_id}/decision",
    "/api/review/items/{suggestion_id}/retag",
    "/api/review/retag-flagged",
    "/api/review/bulk-accept",
    "/api/categories",
    "/api/categories/{category_id}",
    "/api/categories/{category_id}/versions",
    "/api/classifier-versions",
}


NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
POISON = "POISONED-TRANSCRIPT-TEXT"


def _status(session: Session, *, age_s: float, stt_state: str = "ready") -> None:
    session.add(
        WorkerStatus(
            id=WORKER_ROW_ID,
            started_at=NOW - timedelta(seconds=age_s + 600),
            last_seen_at=NOW - timedelta(seconds=age_s),
            stt_model_name="FluidVoice-Labs/fluid-speech-pro-onnx",
            stt_model_version="rev:fa588e9f87f1b9ad",
            stt_state=stt_state,
        )
    )
    session.commit()


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch) -> datetime:
    monkeypatch.setattr("voiceintake.api.routers.system._now", lambda: NOW)
    return NOW


def test_health_ok(client: TestClient, settings: Settings, frozen: datetime, session: Session) -> None:
    _status(session, age_s=240)  # the scenario "Healthy worker": last written 4 minutes ago
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {
        "db": "ok",
        "llm_key_configured": False,
        "worker": {
            "state": "ok",
            "last_seen_at": (NOW - timedelta(seconds=240)).isoformat().replace("+00:00", "Z"),
            "stt_model_name": "FluidVoice-Labs/fluid-speech-pro-onnx",
            "stt_model_version": "rev:fa588e9f87f1b9ad",
            "stt_state": "ready",
        },
    }
    assert "stt_model_cached" not in r.json()  # row 23


def test_worker_seen_within_the_threshold_is_ok(client: TestClient, frozen: datetime, session: Session) -> None:
    _status(session, age_s=600)  # 10 minutes: one missed write
    assert client.get("/api/health").json()["worker"]["state"] == "ok"


def test_worker_exactly_at_the_threshold_is_ok_and_after_it_stale(
    client: TestClient, frozen: datetime, session: Session
) -> None:
    assert WORKER_STALE_AFTER_S == 660
    _status(session, age_s=WORKER_STALE_AFTER_S)
    assert client.get("/api/health").json()["worker"]["state"] == "ok"
    session.execute(text("UPDATE worker_status SET last_seen_at = last_seen_at - interval '1 second'"))
    session.commit()
    assert client.get("/api/health").json()["worker"]["state"] == "stale"


def test_worker_not_seen_for_twelve_minutes_is_stale_with_the_last_seen_time(
    client: TestClient, frozen: datetime, session: Session
) -> None:
    _status(session, age_s=720)
    r = client.get("/api/health")
    assert r.status_code == 200  # a worker problem never fails the api's healthcheck (row 27)
    worker = r.json()["worker"]
    assert worker["state"] == "stale"
    assert worker["last_seen_at"] == (NOW - timedelta(seconds=720)).isoformat().replace("+00:00", "Z")


def test_worker_never_seen(client: TestClient, frozen: datetime) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["worker"] == {
        "state": "never_seen",
        "last_seen_at": None,
        "stt_model_name": None,
        "stt_model_version": None,
        "stt_state": None,
    }


@pytest.mark.parametrize("stt_state", ["starting", "model_missing", "config_error"])
def test_a_worker_that_cannot_transcribe_is_seen_ok_with_its_state(
    client: TestClient, frozen: datetime, session: Session, stt_state: str
) -> None:
    _status(session, age_s=30, stt_state=stt_state)
    r = client.get("/api/health")
    assert r.status_code == 200
    assert (r.json()["worker"]["state"], r.json()["worker"]["stt_state"]) == ("ok", stt_state)


def test_health_status_carries_no_text_or_path(
    client: TestClient, settings: Settings, session: Session, tmp_path: Path
) -> None:
    from voiceintake.stt.engine import Segment
    from voiceintake.stt.fake import FakeEngine
    from voiceintake.worker.status import StatusReporter
    from voiceintake.worker.transcribe import process_one

    rec = make_recording(session, raw_path=str(tmp_path / "raw-data" / "secret-name.mp3"))
    make_job(session, rec, JobKind.transcribe, JobStatus.queued)
    session.commit()
    (tmp_path / "raw-data").mkdir()
    (tmp_path / "raw-data" / "secret-name.mp3").write_bytes(b"audio")
    factory = sessionmaker(session.get_bind(), expire_on_commit=False)
    engine = FakeEngine(segments=[Segment(0.0, 1.0, POISON)])
    assert process_one(factory, engine, settings, transcripts_dir=tmp_path / "transcriptions")
    assert StatusReporter(factory, settings).tick(SttState.ready)
    with factory() as s:
        row = s.get_one(WorkerStatus, WORKER_ROW_ID)
        stored = " ".join(str(getattr(row, c.name)) for c in WorkerStatus.__table__.columns)
    body = client.get("/api/health").text
    for text_ in (stored, body):
        assert POISON not in text_
        assert str(tmp_path) not in text_ and "secret-name" not in text_ and ".mp3" not in text_


@pytest.mark.parametrize(("key", "expected"), [("", False), ("   ", False), ("sk-test", True)])
def test_health_llm_key(settings: Settings, key: str, expected: bool) -> None:  # noqa: S107 -- test credential
    custom = settings.model_copy(update={"ANTHROPIC_API_KEY": SecretStr(key)})
    reset_telemetry_for_tests()
    with TestClient(create_app(custom)) as c:
        assert c.get("/api/health").json()["llm_key_configured"] is expected
    reset_telemetry_for_tests()


def test_health_with_fakes_needs_no_model_or_key(settings: Settings) -> None:
    custom = settings.model_copy(
        update={"STT_ENGINE": "fake", "LLM_PROVIDER": "fake", "VI_ALLOW_FAKES": True, "ANTHROPIC_API_KEY": None}
    )
    reset_telemetry_for_tests()
    with TestClient(create_app(custom)) as c:
        body = c.get("/api/health").json()
        assert "stt_model_cached" not in body
        assert body["llm_key_configured"] is True
    reset_telemetry_for_tests()


def test_health_db_error(settings: Settings) -> None:
    bad = settings.model_copy(update={"DATABASE_URL": "postgresql+psycopg://x:y@127.0.0.1:1/z"})
    reset_telemetry_for_tests()
    with TestClient(create_app(bad)) as c:
        r = c.get("/api/health")
    reset_telemetry_for_tests()
    assert r.status_code == 503
    assert r.json()["db"] == "error"
    assert r.json()["worker"] is None  # not a stale guess


def test_failed_health_check_is_logged_with_the_error_type_only(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    bad = settings.model_copy(update={"DATABASE_URL": "postgresql+psycopg://x:s3cretpw@127.0.0.1:1/z"})
    reset_telemetry_for_tests()
    with caplog.at_level(logging.WARNING), TestClient(create_app(bad)) as c:
        resp = c.get("/api/health")
    reset_telemetry_for_tests()
    assert resp.status_code == 503
    (record,) = [r for r in caplog.records if r.name == HEALTH_LOGGER]
    assert record.levelno == logging.WARNING
    assert record.getMessage() == "health check failed: the database probe raised OperationalError"
    assert record.exc_info is None  # a traceback would carry the driver's message
    assert "s3cretpw" not in caplog.text
    assert "postgresql" not in caplog.text


def test_failed_health_check_log_never_echoes_the_error_message(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    boom = RuntimeError("postgresql+psycopg://u:hunter2@h/db refused")
    with caplog.at_level(logging.WARNING), patch("sqlalchemy.orm.Session.execute", side_effect=boom):
        resp = client.get("/api/health")
    assert resp.status_code == 503
    (record,) = [r for r in caplog.records if r.name == HEALTH_LOGGER]
    assert record.getMessage() == "health check failed: the database probe raised RuntimeError"
    assert "hunter2" not in caplog.text


def test_healthy_health_check_logs_nothing(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert client.get("/api/health").status_code == 200
    assert not [r for r in caplog.records if r.name == HEALTH_LOGGER]


def test_config_excludes_secrets(client: TestClient, settings: Settings) -> None:
    body = client.get("/api/config").json()
    assert body["RAW_DATA_DIR"] == settings.RAW_DATA_DIR
    assert body["COMPARE_THREADS"] == settings.COMPARE_THREADS == 12
    assert "ANTHROPIC_API_KEY" not in body
    assert "POSTGRES_PASSWORD" not in body


def test_config_redacts_database_url_password(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    custom = Settings(DATABASE_URL="postgresql+psycopg://u:secret@h/db")  # type: ignore[call-arg]
    client.app.state.settings = custom  # type: ignore[attr-defined]
    resp = client.get("/api/config")
    assert "secret" not in resp.text
    assert resp.json()["DATABASE_URL"].endswith("@h/db")


def test_db_outage_returns_error_body(client: TestClient) -> None:
    def boom(*_: object, **__: object) -> None:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    with patch("voiceintake.api.routers.system.compute_stats", boom):
        resp = client.get("/api/stats")
    assert resp.status_code == 503
    assert resp.json() == {"code": "db_error", "message": "database unavailable", "field": None}


def test_other_db_error_is_500(client: TestClient) -> None:
    def boom(*_: object, **__: object) -> None:
        raise ProgrammingError("SELECT 1", {}, Exception("bad"))

    with patch("voiceintake.api.routers.system.compute_stats", boom):
        resp = client.get("/api/stats")
    assert resp.status_code == 500
    assert resp.json()["code"] == "db_error"


def test_health_still_reports_db_error(client: TestClient) -> None:
    with patch("sqlalchemy.orm.Session.execute", side_effect=OperationalError("x", {}, Exception("down"))):
        resp = client.get("/api/health")
    assert resp.status_code == 503
    assert resp.json()["db"] == "error"
    assert resp.json()["worker"] is None


def test_stats_all_keys_present(client: TestClient, session: Session) -> None:
    body = client.get("/api/stats").json()
    assert set(body["pipeline_stages"]) == {s.value for s in PipelineStage}
    assert set(body["transfer_states"]) == {s.value for s in TransferState}
    assert body["buckets"] == {"high": 0, "low": 0, "new": 0}
    assert body["active_jobs"] == 0


def test_stats_counts(client: TestClient, session: Session) -> None:
    rec = make_recording(session, archive_path="ARCHIVE/x.mp3")
    make_job(session, rec, JobKind.transcribe, JobStatus.queued)
    make_recording(session, archive_error="x")
    session.commit()
    body = client.get("/api/stats").json()
    assert body["pipeline_stages"]["transcribing"] == 1
    assert body["pipeline_stages"]["transferred"] == 1
    assert body["error_codes"] == {"archive_error": 1}
    assert body["active_jobs"] == 1


def test_unknown_route_uses_error_body(client: TestClient) -> None:
    r = client.get("/api/nope")
    assert r.status_code == 404
    assert r.json() == {"code": "not_found", "message": "Not Found", "field": None}


def test_method_not_allowed_uses_error_body(client: TestClient) -> None:
    r = client.post("/api/health")
    assert r.status_code == 405
    assert r.json()["code"] == "http_error"


def test_validation_errors(client: TestClient) -> None:
    r = client.get("/api/recordings", params={"limit": 0})
    assert r.status_code == 422
    assert r.json()["code"] == "validation_error"
    assert r.json()["field"] == "limit"
    r = client.get("/api/recordings", params={"stage": "bogus"})
    assert r.status_code == 422
    assert r.json()["field"] == "stage"
    r = client.get("/api/recordings/not-a-uuid")
    assert r.json()["field"] == "recording_id"
    r = client.post("/api/recordings/00000000-0000-0000-0000-000000000000/retry", json={"stage": "bogus"})
    assert r.status_code == 422
    assert r.json()["field"] == "stage"
    r = client.post(
        "/api/recordings/00000000-0000-0000-0000-000000000000/retry",
        content=b"[",
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 422
    assert r.json()["code"] == "validation_error"


def test_openapi_clean(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    assert set(spec["paths"]) == EXPECTED_PATHS
    ids = {op["operationId"] for item in spec["paths"].values() for op in item.values()}
    assert {
        "get_health",
        "list_recordings",
        "retry_recording",
        "get_transfer",
        "decide_review_item",
        "bulk_accept_review_items",
    } <= ids
    assert all(op["tags"] for item in spec["paths"].values() for op in item.values())


def test_openapi_export_module() -> None:
    out = subprocess.run(  # noqa: S603 -- fixed arguments, current interpreter
        [sys.executable, "-m", "voiceintake.api.openapi_export"], capture_output=True, text=True, check=True, timeout=60
    )
    spec = json.loads(out.stdout)
    assert EXPECTED_PATHS <= set(spec["paths"])


def test_openapi_export_main(capsys: pytest.CaptureFixture[str], settings: Settings) -> None:
    from voiceintake.api import openapi_export

    openapi_export.main()
    assert EXPECTED_PATHS <= set(json.loads(capsys.readouterr().out)["paths"])
    runpy.run_module("voiceintake.api.openapi_export", run_name="__main__")
    assert EXPECTED_PATHS <= set(json.loads(capsys.readouterr().out)["paths"])
