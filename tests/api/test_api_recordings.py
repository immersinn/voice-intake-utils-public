# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recordings endpoints and the pipeline-status scenarios (spec `pipeline-status`)."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from db_helpers import (
    assign,
    make_job,
    make_recording,
    make_review,
    make_suggestion,
    make_transcript,
    seed_category,
)
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from voiceintake.config import Settings
from voiceintake.db.enums import JobKind, JobStatus, ReviewAction, SuggestionStatus, TranscriptStatus
from voiceintake.db.models import Job, Recording, Review, Transcript, TransferItem, TransferRun
from voiceintake.stt.model_files import pinned_info

PINNED = pinned_info()

MISSING = "00000000-0000-0000-0000-000000000000"


def _one(client: TestClient, rec: Recording) -> dict:
    r = client.get(f"/api/recordings/{rec.id}")
    assert r.status_code == 200
    return r.json()


def test_scenario_derived_stage(client: TestClient, session: Session) -> None:
    rec = make_recording(session, archive_path="ARCHIVE/x.mp3")
    t = make_transcript(session, rec, TranscriptStatus.done)
    s = make_suggestion(session, t, SuggestionStatus.pending, input_sha256="ef" * 32)
    session.commit()
    body = _one(client, rec)
    assert (body["transfer_state"], body["pipeline_stage"]) == ("archived", "tagged")
    assert body["done_transcript_id"] == str(t.id)
    assert body["pending_suggestion_id"] == str(s.id)
    # the detail's suggestion carries the text-free handles to rebuild the first model call
    (suggestion,) = body["suggestions"]
    assert (suggestion["id"], suggestion["classifier_version_id"]) == (str(s.id), str(s.classifier_version_id))
    assert suggestion["input_sha256"] == "ef" * 32


def test_scenario_archive_lags_transcription(client: TestClient, session: Session) -> None:
    rec = make_recording(session, archive_error="disk full")
    t = make_transcript(session, rec, TranscriptStatus.done)
    assign(session, rec, make_suggestion(session, t, SuggestionStatus.reviewed), seed_category(session))
    session.commit()
    body = _one(client, rec)
    assert (body["transfer_state"], body["pipeline_stage"]) == ("archive_pending", "reviewed")
    assert body["archive_error"] == "disk full"
    assert body["error_code"] == "archive_error"
    assert body["assignment"]["category_name"] == "Journal"
    assert body["assignment"]["category_version"] == 1


def test_scenario_backfilled(client: TestClient, session: Session) -> None:
    rec = make_recording(session, origin="backfill", device_path=None, source_folder=None)
    session.commit()
    assert _one(client, rec)["transfer_state"] == "not_on_recorder"


def test_scenario_re_review_pending(client: TestClient, session: Session) -> None:
    rec = make_recording(session, archive_path="ARCHIVE/x.mp3")
    t = make_transcript(session, rec, TranscriptStatus.done)
    assign(session, rec, make_suggestion(session, t, SuggestionStatus.reviewed), seed_category(session))
    make_suggestion(session, t, SuggestionStatus.pending)
    session.commit()
    body = _one(client, rec)
    assert body["pipeline_stage"] == "tagged"
    assert body["assignment"] is not None


def test_stage_precedence_and_failed_filter(client: TestClient, session: Session) -> None:
    ok = make_recording(session)
    bad = make_recording(session)
    gone = make_recording(session, discarded_at=datetime.now(UTC))
    make_job(session, bad, JobKind.tag, JobStatus.failed, error_code="auth_error", last_error="key rejected")
    make_job(session, gone, JobKind.tag, JobStatus.failed, error_code="auth_error")
    session.commit()
    r = client.get("/api/recordings", params={"stage": "failed"}).json()
    assert r["total"] == 1
    row = r["items"][0]
    assert row["id"] == str(bad.id)
    assert (row["error_code"], row["error_message"]) == ("auth_error", "key rejected")
    assert row["latest_job"]["kind"] == "tag"
    assert row["latest_job"]["status"] == "failed"
    assert client.get("/api/recordings", params={"stage": "discarded"}).json()["items"][0]["id"] == str(gone.id)
    assert client.get("/api/recordings", params={"stage": "transferred"}).json()["items"][0]["id"] == str(ok.id)


def test_filters_and_search(client: TestClient, session: Session) -> None:
    a = make_recording(session, original_name="alpha_1.mp3", source_folder="Thoughts", archive_path="A/a")
    b = make_recording(session, original_name="beta.mp3", source_folder="Work", device_path="REC_FILE/Work/beta.mp3")
    session.commit()

    def ids(**params: str) -> list[str]:
        return sorted(i["id"] for i in client.get("/api/recordings", params=params).json()["items"])

    assert ids(folder="Work") == [str(b.id)]
    assert ids(transfer_state="archived") == [str(a.id)]
    assert ids(transfer_state="archive_pending") == [str(b.id)]
    assert ids(q="ALPHA") == [str(a.id)]
    assert ids(q="REC_FILE/Work") == [str(b.id)]
    assert ids(q="alpha_") == [str(a.id)]
    assert ids(q="%") == []
    # Not a short prefix: it is the creation time, and both recordings may be made in the same millisecond.
    assert ids(q=str(b.id)[:-1]) == [str(b.id)]
    assert ids(error_code="archive_error") == []
    c = make_recording(session, archive_error="x")
    session.commit()
    assert ids(error_code="archive_error") == [str(c.id)]


def test_pagination_and_ordering(client: TestClient, session: Session) -> None:
    now = datetime.now(UTC)
    recs = [make_recording(session, recorded_at=now - timedelta(hours=i)) for i in range(3)]
    nodate = make_recording(session, recorded_at=None)
    session.commit()
    full = client.get("/api/recordings").json()
    assert full["total"] == 4
    assert [i["id"] for i in full["items"]] == [str(r.id) for r in recs] + [str(nodate.id)]
    page = client.get("/api/recordings", params={"limit": 2, "offset": 1}).json()
    assert page["total"] == 4
    assert [i["id"] for i in page["items"]] == [str(recs[1].id), str(recs[2].id)]


def test_detail_timeline_and_items(client: TestClient, session: Session) -> None:
    now = datetime.now(UTC)
    rec = make_recording(
        session, verified_at=now, archive_error="locked", discarded_at=now + timedelta(minutes=5), archive_path=None
    )
    rec.pulled_at = now - timedelta(minutes=1)
    run = TransferRun(
        device_label="IC", device_id="d", trigger="cli", status="partial", started_at=now - timedelta(minutes=2)
    )
    session.add(run)
    session.flush()
    session.add(
        TransferItem(
            run_id=run.id,
            recording_id=rec.id,
            device_path="REC_FILE/x.mp3",
            copy_outcome="copied",
            archive_outcome="archive_failed",
            error_code="archive_error",
        )
    )
    make_job(session, rec, JobKind.transcribe, JobStatus.failed, error_code="decode_error", last_error="bad")
    rec.archived_at = now + timedelta(minutes=1)
    rec.archive_path = "ARCHIVE/x.mp3"
    session.commit()
    body = _one(client, rec)
    events = [e["event"] for e in body["timeline"]]
    assert events[0] == "seen_in_run"
    assert {"pulled", "verified", "archived", "archive_failed", "discarded", "job_transcribe_failed"} <= set(events)
    ats = [e["at"] for e in body["timeline"]]
    assert ats == sorted(ats)
    job_event = next(e for e in body["timeline"] if e["event"].startswith("job_"))
    assert job_event["error_code"] == "decode_error"
    assert body["transfer_items"][0]["archive_outcome"] == "archive_failed"
    assert body["transfer_items"][0]["run_id"] == str(run.id)
    assert body["transcripts"] == body["suggestions"] == body["reviews"] == []


def test_detail_names_a_category_as_it_was_at_the_stored_version(client: TestClient, session: Session) -> None:
    journal = seed_category(session, "Journal")
    rec = make_recording(session)
    transcript = make_transcript(session, rec, TranscriptStatus.done)
    old_suggestion = make_suggestion(session, transcript, SuggestionStatus.reviewed, category=journal)
    old_review = make_review(session, old_suggestion, category=journal)
    session.commit()
    assert (
        client.patch(f"/api/categories/{journal.id}", json={"expected_version": 1, "name": "Diary"}).status_code == 200
    )
    session.expire_all()
    new_suggestion = make_suggestion(session, transcript, SuggestionStatus.reviewed, category=journal)
    new_review = make_review(session, new_suggestion, category=journal)
    session.commit()
    assert new_suggestion.best_category_version == new_review.final_category_version == 2

    body = _one(client, rec)
    suggested = {s["id"]: (s["best_category_name"], s["best_category_version"]) for s in body["suggestions"]}
    assert suggested == {str(old_suggestion.id): ("Journal", 1), str(new_suggestion.id): ("Diary", 2)}
    reviewed = {r["id"]: (r["final_category_name"], r["final_category_version"]) for r in body["reviews"]}
    assert reviewed == {str(old_review.id): ("Journal", 1), str(new_review.id): ("Diary", 2)}


def test_not_found(client: TestClient) -> None:
    for method, path, kwargs in [
        ("get", f"/api/recordings/{MISSING}", {}),
        ("get", f"/api/recordings/{MISSING}/audio", {}),
        ("post", f"/api/recordings/{MISSING}/retry", {"json": {"stage": "tag"}}),
        ("post", f"/api/recordings/{MISSING}/undiscard", {}),
        ("get", f"/api/transfers/{MISSING}", {}),
    ]:
        r = client.request(method, path, **kwargs)
        assert r.status_code == 404, path
        assert r.json()["code"] == "not_found"


def test_retry_happy_path(client: TestClient, session: Session) -> None:
    rec = make_recording(session)
    make_job(session, rec, JobKind.tag, JobStatus.done)
    job = make_job(
        session, rec, JobKind.tag, JobStatus.failed, attempts=3, error_code="llm_unavailable", last_error="down"
    )
    session.commit()
    r = client.post(f"/api/recordings/{rec.id}/retry", json={"stage": "tag"})
    assert r.status_code == 200
    body = r.json()
    assert (body["id"], body["status"], body["attempts"]) == (job.id, "queued", 0)
    assert body["last_error"] == "down"
    assert body["error_code"] is None
    session.expire_all()
    assert session.get(Job, job.id).status == "queued"  # type: ignore[union-attr]
    assert _one(client, rec)["pipeline_stage"] == "tagging"


def test_retry_transcribe_refused_when_already_transcribed(client: TestClient, session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.transcribe, JobStatus.failed, attempts=3)
    make_transcript(
        session, rec, TranscriptStatus.done, model_name=PINNED.model_name, model_version=PINNED.model_version
    )
    session.commit()
    r = client.post(f"/api/recordings/{rec.id}/retry", json={"stage": "transcribe"})
    assert r.status_code == 409
    assert r.json()["code"] == "stale_status"
    assert "already transcribed" in r.json()["message"]
    session.expire_all()
    assert session.get(Job, job.id).status == "failed"  # type: ignore[union-attr]


def test_retry_of_a_failed_re_transcription_requeues_it(client: TestClient, session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.transcribe, JobStatus.failed, attempts=3, error_code="io_error")
    old = make_transcript(session, rec, TranscriptStatus.done, model_name="fluid/int8", model_version="rev:old")
    make_transcript(session, rec, TranscriptStatus.failed, version=2, error_code="io_error")
    session.commit()
    assert _one(client, rec)["pipeline_stage"] == "failed"
    r = client.post(f"/api/recordings/{rec.id}/retry", json={"stage": "transcribe"})
    assert r.status_code == 200 and r.json()["status"] == "queued"
    session.expire_all()
    assert session.get(Job, job.id).status == "queued"  # type: ignore[union-attr]
    assert _one(client, rec)["pipeline_stage"] == "transcribing"
    # the outdated transcript is still `done` and its detail page still renders
    assert client.get(f"/api/recordings/{rec.id}").status_code == 200
    detail = client.get(f"/api/transcripts/{old.id}")
    assert detail.status_code == 200 and detail.json()["status"] == "done"


def test_supersede_reason_is_in_no_api_response(client: TestClient, session: Session) -> None:
    rec = make_recording(session)
    reason = "model switch: fluid/int8 rev:old -> fluid/pro rev:new"
    old = make_transcript(session, rec, TranscriptStatus.superseded, version=2, supersede_reason=reason)
    new = make_transcript(session, rec, TranscriptStatus.done, version=3)
    session.commit()
    for url in (
        f"/api/recordings/{rec.id}",
        f"/api/transcripts/{old.id}",
        f"/api/transcripts/{new.id}",
        "/api/recordings",
    ):
        r = client.get(url)
        assert r.status_code == 200, url
        assert "supersede_reason" not in r.text and "model switch" not in r.text, url


def test_retry_conflicts(client: TestClient, session: Session) -> None:
    rec = make_recording(session)
    make_job(session, rec, JobKind.transcribe, JobStatus.failed)
    make_job(session, rec, JobKind.tag, JobStatus.queued)
    session.commit()
    for stage in ("tag", "transcribe"):
        if stage == "transcribe":
            continue
        r = client.post(f"/api/recordings/{rec.id}/retry", json={"stage": stage})
        assert r.status_code == 409
        assert r.json()["code"] == "stale_status"
    other = make_recording(session)
    session.commit()
    r = client.post(f"/api/recordings/{other.id}/retry", json={"stage": "transcribe"})
    assert r.status_code == 409


def test_undiscard(client: TestClient, session: Session) -> None:
    rec = make_recording(session, discarded_at=datetime.now(UTC))
    session.commit()
    r = client.post(f"/api/recordings/{rec.id}/undiscard")
    assert r.status_code == 200
    assert r.json()["discarded_at"] is None
    assert r.json()["pipeline_stage"] == "transferred"
    again = client.post(f"/api/recordings/{rec.id}/undiscard")
    assert again.status_code == 409
    assert again.json()["code"] == "stale_status"


def _discarded(session: Session) -> tuple[Recording, Transcript, Review]:
    """A recording discarded through its reviewed suggestion (the discard review is the standing decision)."""
    rec = make_recording(session, discarded_at=datetime.now(UTC))
    t = make_transcript(session, rec, TranscriptStatus.done)
    s = make_suggestion(session, t, SuggestionStatus.reviewed)
    return rec, t, make_review(session, s, ReviewAction.discard)


def _tag_jobs(session: Session, rec: Recording) -> list[Job]:
    session.expire_all()
    return list(session.scalars(select(Job).where(Job.recording_id == rec.id, Job.kind == JobKind.tag.value)))


def test_undiscard_queues_a_tag_job_marks_the_review_undone_and_returns_to_tagging(
    client: TestClient, session: Session
) -> None:
    rec, t, review = _discarded(session)
    session.commit()
    r = client.post(f"/api/recordings/{rec.id}/undiscard")
    assert r.status_code == 200
    body = r.json()
    assert (body["discarded_at"], body["pipeline_stage"], body["assignment"]) == (None, "tagging", None)
    assert body["latest_job"]["kind"] == "tag"
    (job,) = _tag_jobs(session, rec)
    assert (job.status, job.transcript_id) == ("queued", t.id)
    (shown,) = body["reviews"]
    assert shown["id"] == str(review.id) and shown["undone_at"] is not None
    assert [e["event"] for e in body["timeline"] if e["event"].endswith("discarded")] == ["discarded", "undiscarded"]


def test_undiscard_does_not_restore_the_assignment(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    rec = make_recording(session)
    t = make_transcript(session, rec, TranscriptStatus.done)
    assign(session, rec, make_suggestion(session, t, SuggestionStatus.reviewed), journal)
    discard = make_review(session, make_suggestion(session, t, SuggestionStatus.reviewed), ReviewAction.discard)
    rec.category_id = rec.category_version = rec.assigned_review_id = rec.assigned_at = None
    rec.discarded_at = datetime.now(UTC)
    session.commit()
    body = client.post(f"/api/recordings/{rec.id}/undiscard").json()
    assert body["assignment"] is None and body["pipeline_stage"] == "tagging"
    undone = {r["id"]: r["undone_at"] for r in body["reviews"]}
    assert undone[str(discard.id)] is not None
    assert sum(v is not None for v in undone.values()) == 1  # the earlier accept is not touched


def test_undiscard_marks_every_discard_of_the_period_undone(client: TestClient, session: Session) -> None:
    rec, t, first = _discarded(session)
    # a second pending suggestion discarded while the recording already was
    second = make_review(session, make_suggestion(session, t, SuggestionStatus.reviewed), ReviewAction.discard)
    session.commit()
    body = client.post(f"/api/recordings/{rec.id}/undiscard").json()
    undone = {r["id"]: r["undone_at"] for r in body["reviews"]}
    assert undone[str(first.id)] is not None and undone[str(second.id)] is not None
    assert [e["event"] for e in body["timeline"]].count("undiscarded") == 2


def test_undiscard_while_transcribing_leaves_the_tag_to_the_transcription(client: TestClient, session: Session) -> None:
    rec, _, _ = _discarded(session)
    make_job(session, rec, JobKind.transcribe, JobStatus.running)
    session.commit()
    body = client.post(f"/api/recordings/{rec.id}/undiscard").json()
    assert body["discarded_at"] is None
    assert _tag_jobs(session, rec) == []


def test_undiscard_reuses_an_active_tag_job(client: TestClient, session: Session) -> None:
    rec, _, _ = _discarded(session)
    running = make_job(session, rec, JobKind.tag, JobStatus.running)
    session.commit()
    assert client.post(f"/api/recordings/{rec.id}/undiscard").status_code == 200
    (job,) = _tag_jobs(session, rec)
    assert (job.id, job.status) == (running.id, "running")


def test_undiscard_without_a_done_transcript_only_clears_the_flag(client: TestClient, session: Session) -> None:
    rec = make_recording(session, discarded_at=datetime.now(UTC))
    make_transcript(session, rec, TranscriptStatus.failed)
    session.commit()
    body = client.post(f"/api/recordings/{rec.id}/undiscard").json()
    assert (body["discarded_at"], body["pipeline_stage"], body["reviews"]) == (None, "transferred", [])
    assert _tag_jobs(session, rec) == []


def test_undiscard_refused_when_not_discarded_changes_nothing(client: TestClient, session: Session) -> None:
    rec = make_recording(session)
    make_transcript(session, rec, TranscriptStatus.done)
    session.commit()
    r = client.post(f"/api/recordings/{rec.id}/undiscard")
    assert (r.status_code, r.json()["code"]) == (409, "stale_status")
    assert _tag_jobs(session, rec) == []


def test_a_second_discard_after_the_retag_works_and_is_the_one_undone_next(
    client: TestClient, session: Session
) -> None:
    rec, t, first = _discarded(session)
    session.commit()
    assert client.post(f"/api/recordings/{rec.id}/undiscard").status_code == 200
    # the worker ran the job: a new pending suggestion; the reviewer discards it again
    (job,) = _tag_jobs(session, rec)
    job.status = JobStatus.done.value
    pending = make_suggestion(session, t, SuggestionStatus.pending)
    session.commit()
    r = client.post(
        f"/api/review/items/{pending.id}/decision", json={"action": "discard", "expected_status": "pending"}
    )
    assert r.status_code == 200
    body = client.get(f"/api/recordings/{rec.id}").json()
    assert body["pipeline_stage"] == "discarded"
    standing = [v for v in body["reviews"] if v["undone_at"] is None]
    assert [v["action"] for v in standing] == ["discard"] and standing[0]["id"] != str(first.id)

    again = client.post(f"/api/recordings/{rec.id}/undiscard").json()
    assert again["pipeline_stage"] == "tagging"
    assert all(v["undone_at"] is not None for v in again["reviews"])
    assert [e["event"] for e in again["timeline"] if e["event"].endswith("discarded")] == [
        "discarded",
        "undiscarded",
        "discarded",
        "undiscarded",
    ]


def _audio(settings: Settings, session: Session, data: bytes = b"0123456789abcdef", name: str = "a.mp3") -> Recording:
    raw = Path(settings.RAW_DATA_DIR)
    raw.mkdir(exist_ok=True)
    (raw / name).write_bytes(data)
    rec = make_recording(session, raw_path=f"raw-data/{name}")
    session.commit()
    return rec


def test_audio_full_and_range(client: TestClient, session: Session, settings: Settings) -> None:
    rec = _audio(settings, session)
    full = client.get(f"/api/recordings/{rec.id}/audio")
    assert full.status_code == 200
    assert full.content == b"0123456789abcdef"
    assert full.headers["content-type"] == "audio/mpeg"
    assert full.headers["accept-ranges"] == "bytes"
    part = client.get(f"/api/recordings/{rec.id}/audio", headers={"Range": "bytes=0-9"})
    assert part.status_code == 206
    assert part.content == b"0123456789"
    assert part.headers["content-range"] == "bytes 0-9/16"
    bad = client.get(f"/api/recordings/{rec.id}/audio", headers={"Range": "bytes=100-200"})
    assert bad.status_code == 416


def test_audio_wav_type(client: TestClient, session: Session, settings: Settings) -> None:
    rec = _audio(settings, session, name="b.wav")
    assert client.get(f"/api/recordings/{rec.id}/audio").headers["content-type"] == "audio/wav"
    other = _audio(settings, session, name="c.bin")
    assert client.get(f"/api/recordings/{other.id}/audio").headers["content-type"] == "application/octet-stream"


def test_audio_missing_file_and_outside_root(client: TestClient, session: Session, settings: Settings) -> None:
    Path(settings.RAW_DATA_DIR).mkdir(exist_ok=True)
    nofile = make_recording(session, raw_path="raw-data/absent.mp3")
    escape = make_recording(session, raw_path="../etc/passwd")
    outside = Path(settings.RAW_DATA_DIR).parent / "secret.mp3"
    outside.write_bytes(b"x")
    absolute = make_recording(session, raw_path=str(outside))
    session.commit()
    for rec in (nofile, escape, absolute):
        r = client.get(f"/api/recordings/{rec.id}/audio")
        assert r.status_code == 404, rec.raw_path
        assert r.json()["code"] == "not_found"


def test_unused_uuid_is_valid() -> None:
    assert uuid.UUID(MISSING).int == 0
