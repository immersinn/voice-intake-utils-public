# SPDX-License-Identifier: AGPL-3.0-or-later
"""Review endpoints (spec `tag-review`, and the flagging and re-tag scenarios of `note-tagging`)."""

import base64
import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from db_helpers import (
    assign,
    make_job,
    make_recording,
    make_review,
    make_suggestion,
    make_transcript,
    seed_category,
    wait_for_lock_wait,
)
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from voiceintake import telemetry
from voiceintake.config import Settings
from voiceintake.db.enums import (
    Bucket,
    CategoryKind,
    CategoryOrigin,
    JobKind,
    JobStatus,
    ReviewAction,
    SuggestionStatus,
    TranscriptStatus,
)
from voiceintake.db.models import Category, CategoryVersion, Job, Recording, Review, TagSuggestion, Transcript
from voiceintake.tagging.categories import create_category, edit_category
from voiceintake.tagging.prompt import excerpt, transcript_text

MISSING = "00000000-0000-0000-0000-000000000000"
NOTE = "the word 'Kubernetes' was heard as 'cooper nettys'"
PROPOSAL = {
    "name": "Home Renovation",
    "kind": "project",
    "description": "Notes about renovating the house.",
    "rationale": "No existing category covers it.",
}
HIGH, LOW, NEW = Bucket.high, Bucket.low, Bucket.new


# --- builders and readers ------------------------------------------------------------------------------------------


def _pending(
    session: Session,
    category: Category,
    *,
    bucket: Bucket = HIGH,
    rec: Recording | None = None,
    rec_kw: dict[str, Any] | None = None,
    **kw: Any,
) -> TagSuggestion:
    """A pending suggestion for `category` on `rec` (default: a new recording), on the recording's `done` transcript.

    Passing a recording that already has one models a re-tag: a second suggestion on the same transcript.
    """
    rec = rec or make_recording(session, **(rec_kw or {}))
    transcript = session.scalars(
        select(Transcript).where(Transcript.recording_id == rec.id, Transcript.status == TranscriptStatus.done.value)
    ).first() or make_transcript(session, rec, TranscriptStatus.done)
    if bucket is NEW:
        kw.setdefault("proposed_category", PROPOSAL)
    kw.setdefault("confidence", 0.9 if bucket is HIGH else 0.4)
    return make_suggestion(session, transcript, SuggestionStatus.pending, category=category, bucket=bucket, **kw)


def _rec_of(session: Session, suggestion: TagSuggestion) -> Recording:
    session.expire_all()
    return session.get_one(Recording, session.get_one(Transcript, suggestion.transcript_id).recording_id)


def _reviews_of(session: Session, suggestion: TagSuggestion) -> list[Review]:
    session.expire_all()
    return list(session.scalars(select(Review).where(Review.suggestion_id == suggestion.id)))


def _status_of(session: Session, suggestion: TagSuggestion) -> str:
    session.expire_all()
    return session.get_one(TagSuggestion, suggestion.id).status


def _review_count(session: Session) -> int:
    session.expire_all()
    return session.scalar(select(func.count()).select_from(Review)) or 0


def _decide(client: TestClient, suggestion: TagSuggestion, action: str, status: str = "pending", **extra: Any) -> Any:
    body = {"action": action, "expected_status": status, **extra}
    return client.post(f"/api/review/items/{suggestion.id}/decision", json=body)


def _ids(client: TestClient, **params: Any) -> list[str]:
    r = client.get("/api/review/items", params=params)
    assert r.status_code == 200
    return [i["id"] for i in r.json()["items"]]


def _edit(session: Session, category: Category, **fields: Any) -> None:
    edit_category(session, category.id, expected_version=category.version, edited_by="tester", **fields)
    session.commit()


def _transcript_file(settings: Settings, name: str, segments: list[dict[str, Any]]) -> str:
    root = Path(settings.TRANSCRIPTS_DIR)
    root.mkdir(exist_ok=True)
    path = root / f"{name}.json"
    path.write_text(json.dumps({"segments": segments}), encoding="utf-8")
    return str(path)


# --- queues --------------------------------------------------------------------------------------------------------


def test_scenario_queue_contents(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    high = [_pending(session, journal, bucket=HIGH) for _ in range(3)]
    low = [_pending(session, journal, bucket=LOW) for _ in range(2)]
    new = [_pending(session, journal, bucket=NEW)]
    done = _pending(session, journal, bucket=HIGH)
    done.status = SuggestionStatus.reviewed.value
    gone = _pending(session, journal, bucket=LOW)
    gone.status = SuggestionStatus.superseded.value
    session.commit()

    summary = client.get("/api/review/summary").json()
    assert summary == {
        "pending": {"high": 3, "low": 2, "new": 1},
        "flagged": {"high": 0, "low": 0, "new": 0},
    }
    for bucket, expected in (("high", high), ("low", low), ("new", new)):
        r = client.get("/api/review/items", params={"bucket": bucket}).json()
        assert sorted(i["id"] for i in r["items"]) == sorted(str(s.id) for s in expected)
        assert (r["total"], r["next_cursor"]) == (len(expected), None)
        assert {i["bucket"] for i in r["items"]} == {bucket}
    assert len(_ids(client)) == 6  # no bucket filter: every pending item
    assert client.get("/api/review/items", params={"bucket": "other"}).status_code == 422


def test_empty_queues(client: TestClient) -> None:
    assert client.get("/api/review/summary").json()["pending"] == {"high": 0, "low": 0, "new": 0}
    assert client.get("/api/review/items").json() == {"items": [], "total": 0, "next_cursor": None}


def test_items_are_ordered_by_recorded_at_then_pulled_at(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    t0 = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
    spec = [  # (recorded_at, pulled_at offset in minutes)
        (t0 + timedelta(days=2), 0),
        (None, 5),
        (t0, 10),
        (t0, 3),  # same recorded_at as the one above, pulled earlier
        (None, 1),
        (t0 + timedelta(days=1), 0),
    ]
    made = [
        _pending(session, journal, rec_kw={"recorded_at": rec_at, "pulled_at": t0 + timedelta(minutes=pulled)})
        for rec_at, pulled in spec
    ]
    session.commit()
    expected = [str(made[i].id) for i in (3, 2, 5, 0, 4, 1)]
    assert _ids(client) == expected

    # a cursor resumes after the last item of the previous page, whatever the page size
    for limit in (1, 2, 4):
        walked: list[str] = []
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {"limit": limit, **({"cursor": cursor} if cursor else {})}
            page = client.get("/api/review/items", params=params).json()
            walked += [i["id"] for i in page["items"]]
            assert page["total"] == len(expected)
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert walked == expected


def test_cursor_survives_items_leaving_the_queue(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    t0 = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
    made = [_pending(session, journal, rec_kw={"recorded_at": t0 + timedelta(hours=h)}) for h in range(5)]
    session.commit()
    page = client.get("/api/review/items", params={"limit": 2}).json()
    assert [i["id"] for i in page["items"]] == [str(made[0].id), str(made[1].id)]
    for s in made[:2]:  # the reviewer works through the page; an offset cursor would now skip two items
        assert _decide(client, s, "accept").status_code == 200
    rest = client.get("/api/review/items", params={"limit": 2, "cursor": page["next_cursor"]}).json()
    assert [i["id"] for i in rest["items"]] == [str(made[2].id), str(made[3].id)]
    assert rest["total"] == 3


@pytest.mark.parametrize(
    "cursor",
    [
        "not-base64!",
        base64.urlsafe_b64encode(b"not json").decode(),
        base64.urlsafe_b64encode(b'{"a": 1}').decode(),
        base64.urlsafe_b64encode(b'["x", "y", "z"]').decode(),
        base64.urlsafe_b64encode(b'[null, "2026-03-01T00:00:00+00:00", 7]').decode(),
        base64.urlsafe_b64encode(b"[1, 2]").decode(),
    ],
)
def test_invalid_cursor(client: TestClient, cursor: str) -> None:
    r = client.get("/api/review/items", params={"cursor": cursor})
    assert r.status_code == 422
    assert (r.json()["code"], r.json()["field"]) == ("validation_error", "cursor")


def test_item_flags(client: TestClient, session: Session) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    plain = _pending(session, journal)
    edited = _pending(session, article)
    reviewed_rec = make_recording(session)
    earlier = make_suggestion(
        session,
        make_transcript(session, reviewed_rec, TranscriptStatus.done),
        SuggestionStatus.reviewed,
        category=journal,
    )
    assign(session, reviewed_rec, earlier, journal)
    again = _pending(session, article, rec=reviewed_rec)  # a re-tag of an already reviewed recording
    session.commit()
    _edit(session, article, description="a better description")

    items = {i["id"]: i for i in client.get("/api/review/items").json()["items"]}
    assert (items[str(plain.id)]["category_edited"], items[str(plain.id)]["already_reviewed"]) == (False, False)
    assert items[str(plain.id)]["assignment"] is None
    assert (items[str(edited.id)]["category_edited"], items[str(edited.id)]["already_reviewed"]) == (True, False)
    assert (items[str(edited.id)]["best_category_version"], items[str(edited.id)]["best_category_current_version"]) == (
        1,
        2,
    )
    flagged = items[str(again.id)]
    assert (flagged["category_edited"], flagged["already_reviewed"]) == (True, True)
    assert flagged["assignment"]["category_name"] == "Journal"  # "already reviewed as Journal"
    assert flagged["assignment"]["category_version"] == 1
    assert client.get("/api/review/summary").json()["flagged"] == {"high": 2, "low": 0, "new": 0}


# --- item detail ---------------------------------------------------------------------------------------------------


def test_scenario_open_an_item(client: TestClient, session: Session, settings: Settings) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    segments = [{"start": 0, "end": 2, "text": "alpha  beta"}, {"start": 2, "end": 4, "text": "gamma delta"}]
    json_path = _transcript_file(settings, "t1", segments)
    audio = Path(settings.RAW_DATA_DIR)
    audio.mkdir()
    (audio / "x.mp3").write_bytes(b"ID3audio")
    rec = make_recording(
        session,
        raw_path=str(audio / "x.mp3"),
        recorded_at=datetime(2026, 3, 1, 9, 0, tzinfo=UTC),
        source_folder="Thoughts",
        duration_s=61.5,
    )
    transcript = make_transcript(session, rec, TranscriptStatus.done, json_path=json_path)
    s = make_suggestion(
        session,
        transcript,
        SuggestionStatus.pending,
        category=journal,
        bucket=NEW,
        confidence=0.35,
        rationale="Sounds like a diary entry.",
        alternatives=[{"category_id": str(article.id), "category_version": 1, "confidence": 0.2}],
        proposed_category=PROPOSAL,
        input_sha256="ab" * 32,
    )
    session.commit()

    r = client.get(f"/api/review/items/{s.id}")
    assert r.status_code == 200
    item = r.json()
    assert item["id"] == str(s.id)
    assert (item["recording_id"], item["transcript_id"]) == (str(rec.id), str(transcript.id))
    assert (item["source_folder"], item["original_name"], item["duration_s"]) == ("Thoughts", "261109_1647.mp3", 61.5)
    assert item["recorded_at"].startswith("2026-03-01T09:00")
    assert (item["bucket"], item["status"], item["confidence"]) == ("new", "pending", 0.35)
    assert (item["best_category_name"], item["best_category_version"], item["best_category_active"]) == (
        "Journal",
        1,
        True,
    )
    assert item["rationale"] == "Sounds like a diary entry."
    assert item["alternatives"] == [
        {"category_id": str(article.id), "category_name": "Article", "category_version": 1, "confidence": 0.2}
    ]
    assert item["proposed_category"] == PROPOSAL
    assert item["assignment"] is None
    assert (item["category_edited"], item["already_reviewed"]) == (False, False)
    assert (item["classifier_version"]["provider"], item["classifier_version"]["n_chars"]) == ("anthropic", 10)
    # text-free handles for an evaluation to rebuild the first model call from (`GET /classifier-versions`)
    assert item["classifier_version_id"] == item["classifier_version"]["id"] == str(s.classifier_version_id)
    assert item["input_sha256"] == "ab" * 32
    # the exact text the classifier saw: the first n_chars of the transcript text, whitespace collapsed
    assert item["excerpt"] == excerpt(transcript_text({"segments": segments}), 10) == "alpha beta"
    assert item["transcript_url"] == f"/api/transcripts/{transcript.id}"
    assert client.get(item["transcript_url"]).status_code == 200
    assert item["audio_url"] == f"/api/recordings/{rec.id}/audio"
    played = client.get(item["audio_url"])
    assert (played.status_code, played.content, played.headers["content-type"]) == (200, b"ID3audio", "audio/mpeg")


def test_item_detail_shows_the_current_assignment(client: TestClient, session: Session) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    rec = make_recording(session)
    old = make_suggestion(
        session, make_transcript(session, rec, TranscriptStatus.done), SuggestionStatus.reviewed, category=journal
    )
    assign(session, rec, old, journal)
    s = _pending(session, article, rec=rec)
    session.commit()
    item = client.get(f"/api/review/items/{s.id}").json()
    assert item["already_reviewed"] is True
    assert (item["assignment"]["category_name"], item["assignment"]["category_version"]) == ("Journal", 1)


def test_item_detail_without_a_usable_transcript_file(client: TestClient, session: Session, settings: Settings) -> None:
    journal = seed_category(session)
    bad = Path(settings.TRANSCRIPTS_DIR)
    bad.mkdir()
    (bad / "bad.json").write_text("{not json", encoding="utf-8")
    (bad / "list.json").write_text("[1, 2]", encoding="utf-8")
    outside = bad.parent / "outside.json"
    outside.write_text(json.dumps({"segments": [{"text": "leaked"}]}), encoding="utf-8")
    for path in (None, "no/such.json", str(bad / "bad.json"), str(bad / "list.json"), str(outside)):
        rec = make_recording(session)
        s = make_suggestion(
            session,
            make_transcript(session, rec, TranscriptStatus.done, json_path=path),
            SuggestionStatus.pending,
            category=journal,
        )
        session.commit()
        r = client.get(f"/api/review/items/{s.id}")
        assert r.status_code == 200
        assert r.json()["excerpt"] is None


def test_item_detail_of_a_decided_item_and_unknown_item(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    s = _pending(session, journal)
    session.commit()
    assert _decide(client, s, "accept").status_code == 200
    item = client.get(f"/api/review/items/{s.id}").json()
    assert (item["status"], item["category_edited"], item["already_reviewed"]) == ("reviewed", False, True)
    r = client.get(f"/api/review/items/{MISSING}")
    assert (r.status_code, r.json()["code"]) == (404, "not_found")


# --- decisions: accept, change, accept_new, reject_new, discard ------------------------------------------------------


def test_scenario_accept_high_confidence_suggestion(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    s = _pending(session, journal, bucket=HIGH)
    session.commit()

    r = _decide(client, s, "accept")
    assert r.status_code == 200
    body = r.json()
    assert (body["final_category"]["id"], body["final_category"]["name"]) == (str(journal.id), "Journal")
    assert body["assignment"]["category_name"] == "Journal"
    assert body["discarded_at"] is None
    (review,) = _reviews_of(session, s)
    assert (review.action, review.final_category_id, review.final_category_version) == ("accept", journal.id, 1)
    assert (review.reviewer, review.method, review.transcript_issue, review.note) == ("local", "single", False, None)
    assert review.reviewed_at is not None
    assert body["review"] == {
        "id": str(review.id),
        "action": "accept",
        "reviewed_at": body["review"]["reviewed_at"],
        "suggestion_id": str(s.id),
        "final_category_id": str(journal.id),
        "final_category_name": "Journal",
        "final_category_version": 1,
        "reviewer": "local",
        "method": "single",
        "transcript_issue": False,
        "note": None,
        "undone_at": None,
    }
    assert _status_of(session, s) == "reviewed"
    assert str(s.id) not in _ids(client)
    assert client.get("/api/review/summary").json()["pending"]["high"] == 0


def test_scenario_assignment_written(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    _edit(session, journal, description="version two")
    s = _pending(session, journal)  # made against version 2
    session.commit()
    assert _decide(client, s, "accept").status_code == 200
    rec = _rec_of(session, s)
    (review,) = _reviews_of(session, s)
    assert (rec.category_id, rec.category_version, rec.assigned_review_id) == (journal.id, 2, review.id)
    assert rec.assigned_at is not None
    detail = client.get(f"/api/recordings/{rec.id}").json()
    assert detail["pipeline_stage"] == "reviewed"
    assert (detail["assignment"]["category_name"], detail["assignment"]["category_version"]) == ("Journal", 2)


def test_scenario_assignment_replaced(client: TestClient, session: Session) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    first = _pending(session, journal)
    session.commit()
    assert _decide(client, first, "accept").status_code == 200
    rec = _rec_of(session, first)
    second = _pending(session, journal, rec=rec, bucket=LOW)  # the re-tag's new suggestion
    session.commit()
    assert _decide(client, second, "change", category_id=str(article.id)).status_code == 200

    rec = _rec_of(session, second)
    (review,) = _reviews_of(session, second)
    assert (rec.category_id, rec.category_version, rec.assigned_review_id) == (article.id, 1, review.id)
    assert _review_count(session) == 2  # both reviews stay in the history
    assert [r["action"] for r in client.get(f"/api/recordings/{rec.id}").json()["reviews"]] == ["change", "accept"]


def test_change_in_any_bucket(client: TestClient, session: Session) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    for bucket in (HIGH, LOW, NEW):
        s = _pending(session, journal, bucket=bucket)
        session.commit()
        r = _decide(client, s, "change", category_id=str(article.id))
        assert r.status_code == 200
        (review,) = _reviews_of(session, s)
        assert (review.action, review.final_category_id, review.final_category_version) == ("change", article.id, 1)
        assert _rec_of(session, s).category_id == article.id


@pytest.mark.parametrize("action", ["accept", "change", "reject_new"])
def test_inactive_category_is_refused(client: TestClient, session: Session, action: str) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    s = _pending(session, journal, bucket=NEW)
    session.commit()
    edit_category(session, article.id, expected_version=1, edited_by="t", active=False)
    edit_category(session, journal.id, expected_version=1, edited_by="t", active=False)
    session.commit()
    extra = {} if action == "accept" else {"category_id": str(article.id)}
    r = _decide(client, s, action, **extra)
    assert r.status_code == 422
    assert r.json()["code"] == "category_inactive"
    assert r.json()["field"] == (None if action == "accept" else "category_id")
    assert _review_count(session) == 0
    assert _status_of(session, s) == "pending"
    assert _rec_of(session, s).category_id is None


@pytest.mark.parametrize(
    ("action", "extra", "field"),
    [
        ("change", {}, "category_id"),
        ("reject_new", {}, "category_id"),
        ("accept", {"category_id": str(uuid.uuid4())}, "category_id"),
        ("discard", {"category_id": str(uuid.uuid4())}, "category_id"),
        ("accept_new", {"category_id": str(uuid.uuid4())}, "category_id"),
        ("accept", {"new_category": {"name": "Ideas"}}, "new_category"),
        ("change", {"category_id": str(uuid.uuid4()), "new_category": {"name": "Ideas"}}, "new_category"),
        ("explode", {}, "action"),
        ("accept", {"expected_pending": True}, "expected_pending"),
        ("accept", {"transcript_issue": "maybe"}, "transcript_issue"),
    ],
)
def test_malformed_decisions(
    client: TestClient, session: Session, action: str, extra: dict[str, Any], field: str
) -> None:
    s = _pending(session, seed_category(session), bucket=NEW)
    session.commit()
    r = _decide(client, s, action, **extra)
    assert r.status_code == 422
    assert (r.json()["code"], r.json()["field"]) == ("validation_error", field)
    assert _review_count(session) == 0


def test_decision_without_expected_status_is_refused(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session))
    session.commit()
    r = client.post(f"/api/review/items/{s.id}/decision", json={"action": "accept"})
    assert (r.status_code, r.json()["field"]) == (422, "expected_status")


def test_change_to_an_unknown_category(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session))
    session.commit()
    r = _decide(client, s, "change", category_id=MISSING)
    assert (r.status_code, r.json()["code"]) == (404, "not_found")
    assert _review_count(session) == 0


def test_accept_without_a_suggested_category(client: TestClient, session: Session) -> None:
    rec = make_recording(session)
    s = make_suggestion(
        session, make_transcript(session, rec, TranscriptStatus.done), SuggestionStatus.pending, bucket=HIGH
    )
    session.commit()
    r = _decide(client, s, "accept")
    assert (r.status_code, r.json()["code"], r.json()["field"]) == (422, "validation_error", "action")


def test_scenario_accept_new_category(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    s = _pending(session, journal, bucket=NEW)
    session.commit()

    r = _decide(client, s, "accept_new")  # no edits: the proposal as it is
    assert r.status_code == 200
    created = r.json()["final_category"]
    assert (created["name"], created["kind"], created["origin"], created["active"], created["version"]) == (
        "Home Renovation",
        "project",
        "suggested",
        True,
        1,
    )
    session.expire_all()
    category = session.get_one(Category, uuid.UUID(created["id"]))
    assert category.description == PROPOSAL["description"]
    assert [
        (v.version, v.edited_by)
        for v in session.scalars(select(CategoryVersion).where(CategoryVersion.category_id == category.id))
    ] == [(1, "local")]
    (review,) = _reviews_of(session, s)
    assert (review.action, review.final_category_id, review.final_category_version) == ("accept_new", category.id, 1)
    rec = _rec_of(session, s)
    assert (rec.category_id, rec.category_version, rec.assigned_review_id) == (category.id, 1, review.id)
    assert _status_of(session, s) == "reviewed"
    listed = {c["name"]: c for c in client.get("/api/categories").json()["items"]}
    assert (listed["Home Renovation"]["origin"], listed["Home Renovation"]["usage_count"]) == ("suggested", 1)


def test_accept_new_with_edits(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session), bucket=NEW)
    session.commit()
    r = _decide(
        client,
        s,
        "accept_new",
        new_category={"name": "  House Project ", "kind": "article", "description": "Edited description."},
    )
    created = r.json()["final_category"]
    assert (created["name"], created["kind"]) == ("House Project", "article")
    session.expire_all()
    assert session.get_one(Category, uuid.UUID(created["id"])).description == "Edited description."

    partly = _pending(session, seed_category(session), bucket=NEW)
    session.commit()
    created = _decide(client, partly, "accept_new", new_category={"name": "Garden"}).json()["final_category"]
    assert (created["name"], created["kind"]) == ("Garden", "project")  # kind and description from the proposal


def test_scenario_catch_all_name_entered(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session), bucket=NEW)
    session.commit()
    r = _decide(client, s, "accept_new", new_category={"name": "Other"})
    assert r.status_code == 422
    assert (r.json()["code"], r.json()["field"]) == ("reserved_name", "name")
    # nothing was written: no category, no review, the item is still pending
    assert _review_count(session) == 0
    assert session.scalar(select(func.count()).select_from(Category)) == 3
    assert _status_of(session, s) == "pending"
    assert _rec_of(session, s).category_id is None


def test_accept_new_duplicate_and_invalid_names(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session), bucket=NEW)
    session.commit()
    r = _decide(client, s, "accept_new", new_category={"name": "journal"})
    assert (r.status_code, r.json()["code"], r.json()["field"]) == (422, "duplicate_name", "name")
    for edit, field in (
        ({"name": "  "}, "name"),
        ({"description": " "}, "description"),
    ):
        r = _decide(client, s, "accept_new", new_category=edit)
        assert (r.status_code, r.json()["code"], r.json()["field"]) == (422, "validation_error", field)
    r = _decide(client, s, "accept_new", new_category={"kind": "essay"})
    assert r.status_code == 422
    assert _review_count(session) == 0
    assert session.scalar(select(func.count()).select_from(Category)) == 3


def test_two_accepts_of_the_same_new_name_at_once_leave_one_category_and_a_422(
    client: TestClient, session: Session, migrated_engine: Engine
) -> None:
    """Both pass the name check; the unique index lets one create it. The other is a 422 `duplicate_name`, not a 500."""
    first = _pending(session, seed_category(session), bucket=NEW)
    second = _pending(session, seed_category(session), bucket=NEW)
    session.commit()
    with Session(migrated_engine) as winner, ThreadPoolExecutor(max_workers=1) as pool:
        # the first accept, still uncommitted: it holds the name in the unique index
        create_category(
            winner,
            name=PROPOSAL["name"],
            kind=CategoryKind.project.value,
            description="d",
            origin=CategoryOrigin.suggested,
            edited_by="tester",
        )
        loser = pool.submit(_decide, client, second, "accept_new")  # its name check cannot see the uncommitted row
        wait_for_lock_wait(migrated_engine)
        winner.commit()
        r = loser.result(timeout=10)
    assert (r.status_code, r.json()["code"], r.json()["field"]) == (422, "duplicate_name", "name")
    assert _review_count(session) == 0
    assert _status_of(session, second) == "pending"
    assert _rec_of(session, second).category_id is None
    assert session.scalar(select(func.count()).select_from(Category).where(Category.name == PROPOSAL["name"])) == 1
    assert _decide(client, first, "accept_new").status_code == 422  # the name is taken now, by the plain check


def test_accept_new_without_a_proposal(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session), bucket=NEW, proposed_category=None)
    session.commit()
    r = _decide(client, s, "accept_new")
    assert (r.status_code, r.json()["field"]) == (422, "name")


@pytest.mark.parametrize("bucket", [HIGH, LOW])
@pytest.mark.parametrize("action", ["accept_new", "reject_new"])
def test_new_actions_apply_to_the_new_bucket_only(
    client: TestClient, session: Session, action: str, bucket: Bucket
) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    s = _pending(session, journal, bucket=bucket)
    session.commit()
    extra = {"category_id": str(article.id)} if action == "reject_new" else {}
    r = _decide(client, s, action, **extra)
    assert (r.status_code, r.json()["code"], r.json()["field"]) == (422, "validation_error", "action")
    assert _review_count(session) == 0


def test_reject_new_assigns_an_existing_category(client: TestClient, session: Session) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    s = _pending(session, journal, bucket=NEW)
    session.commit()
    r = _decide(client, s, "reject_new", category_id=str(article.id))
    assert r.status_code == 200
    (review,) = _reviews_of(session, s)
    assert (review.action, review.final_category_id, review.final_category_version) == ("reject_new", article.id, 1)
    assert _rec_of(session, s).category_id == article.id
    assert session.scalar(select(func.count()).select_from(Category)) == 3  # the proposal created nothing


@pytest.mark.parametrize("bucket", [HIGH, LOW, NEW])
def test_scenario_discard(client: TestClient, session: Session, bucket: Bucket) -> None:
    journal = seed_category(session)
    s = _pending(session, journal, bucket=bucket)
    session.commit()
    r = _decide(client, s, "discard")
    assert r.status_code == 200
    body = r.json()
    assert (body["final_category"], body["assignment"]) == (None, None)
    assert body["discarded_at"] is not None
    rec = _rec_of(session, s)
    (review,) = _reviews_of(session, s)
    assert (review.action, review.final_category_id, review.final_category_version) == ("discard", None, None)
    assert (rec.category_id, rec.category_version, rec.assigned_review_id, rec.assigned_at) == (None, None, None, None)
    assert rec.discarded_at is not None
    assert _status_of(session, s) == "reviewed"
    assert client.get(f"/api/recordings/{rec.id}").json()["pipeline_stage"] == "discarded"
    assert client.get("/api/review/summary").json()["pending"] == {"high": 0, "low": 0, "new": 0}
    assert _ids(client) == []


def test_discard_clears_an_existing_assignment_and_undiscard_does_not_restore_it(
    client: TestClient, session: Session
) -> None:
    journal = seed_category(session)
    first = _pending(session, journal)
    session.commit()
    assert _decide(client, first, "accept").status_code == 200
    rec = _rec_of(session, first)
    second = _pending(session, journal, rec=rec, bucket=LOW)
    session.commit()
    assert _decide(client, second, "discard").status_code == 200
    rec = _rec_of(session, second)
    assert (rec.category_id, rec.assigned_review_id) == (None, None)
    assert rec.discarded_at is not None
    assert _review_count(session) == 2

    r = client.post(f"/api/recordings/{rec.id}/undiscard")
    assert r.status_code == 200
    body = r.json()
    assert (body["assignment"], body["pipeline_stage"]) == (
        None,
        "tagging",
    )  # the old assignment is not back, a re-tag runs
    assert _rec_of(session, second).category_id is None


def test_a_discarded_recording_only_takes_a_discard(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    s = _pending(session, journal, rec_kw={"discarded_at": datetime.now(UTC)})
    session.commit()
    r = _decide(client, s, "accept")
    assert (r.status_code, r.json()["code"]) == (409, "stale_status")
    assert "discarded" in r.json()["message"]
    first_discarded_at = _rec_of(session, s).discarded_at
    assert _decide(client, s, "discard").status_code == 200  # clears the queue item, keeps the original time
    assert _rec_of(session, s).discarded_at == first_discarded_at
    assert _status_of(session, s) == "reviewed"


# --- concurrency -----------------------------------------------------------------------------------------------------


def test_scenario_concurrent_edit(client: TestClient, session: Session) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    s = _pending(session, journal)
    session.commit()
    assert _decide(client, s, "accept").status_code == 200  # "another tab" won
    r = _decide(client, s, "change", category_id=str(article.id))  # the stale view still says pending
    assert r.status_code == 409
    assert r.json()["code"] == "stale_status"
    (review,) = _reviews_of(session, s)
    assert review.action == "accept"
    assert _rec_of(session, s).category_id == journal.id


@pytest.mark.parametrize(
    ("current", "expected"),
    [("pending", "reviewed"), ("pending", "superseded"), ("reviewed", "reviewed"), ("superseded", "pending")],
)
def test_expected_status_must_match_and_the_item_must_be_pending(
    client: TestClient, session: Session, current: str, expected: str
) -> None:
    s = _pending(session, seed_category(session))
    s.status = current
    session.commit()
    r = _decide(client, s, "accept", status=expected)
    assert (r.status_code, r.json()["code"]) == (409, "stale_status")
    assert _review_count(session) == 0
    assert _rec_of(session, s).category_id is None


def test_decision_on_an_unknown_item(client: TestClient) -> None:
    r = client.post(f"/api/review/items/{MISSING}/decision", json={"action": "discard", "expected_status": "pending"})
    assert (r.status_code, r.json()["code"]) == (404, "not_found")


# --- transcript problem and note -------------------------------------------------------------------------------------


def test_scenario_transcript_problem_flagged(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session), bucket=LOW)
    session.commit()
    r = _decide(client, s, "accept", transcript_issue=True, note=NOTE)
    assert r.status_code == 200
    assert (r.json()["review"]["transcript_issue"], r.json()["review"]["note"]) == (True, NOTE)
    (review,) = _reviews_of(session, s)
    assert (review.transcript_issue, review.note, review.method, review.action) == (True, NOTE, "single", "accept")
    assert _rec_of(session, s).category_id is not None  # the decision is otherwise unchanged
    reviews = client.get(f"/api/recordings/{_rec_of(session, s).id}").json()["reviews"]
    assert (reviews[0]["transcript_issue"], reviews[0]["note"]) == (True, NOTE)


def test_scenario_decision_without_a_flag(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session))
    session.commit()
    assert _decide(client, s, "discard").status_code == 200
    (review,) = _reviews_of(session, s)
    assert (review.transcript_issue, review.note, review.method) == (False, None, "single")


def test_a_discard_can_carry_the_flag_and_a_note(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session))
    session.commit()
    assert _decide(client, s, "discard", transcript_issue=True, note="just noise").status_code == 200
    (review,) = _reviews_of(session, s)
    assert (review.action, review.transcript_issue, review.note) == ("discard", True, "just noise")


@pytest.mark.parametrize(
    ("sent", "stored"),
    [
        ("  trimmed  ", "trimmed"),
        ("", None),
        ("   \n\t ", None),
        (None, None),
        ("x" * 500, "x" * 500),
        ("  " + "x" * 500 + "  ", "x" * 500),  # the limit counts the trimmed note
        ("multi\nline", "multi\nline"),
    ],
)
def test_note_is_trimmed_and_blank_is_null(
    client: TestClient, session: Session, sent: str | None, stored: str | None
) -> None:
    s = _pending(session, seed_category(session))
    session.commit()
    r = _decide(client, s, "accept", note=sent)
    assert r.status_code == 200
    (review,) = _reviews_of(session, s)
    assert review.note == stored
    assert review.transcript_issue is False


def test_note_over_500_characters_is_refused(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session))
    session.commit()
    too_long = "n" * 501
    r = _decide(client, s, "accept", note=too_long)
    assert r.status_code == 422
    assert (r.json()["code"], r.json()["field"]) == ("validation_error", "note")
    assert too_long not in r.text  # the error does not echo the note
    assert _review_count(session) == 0
    assert _status_of(session, s) == "pending"


# --- telemetry: the note stays in the database -----------------------------------------------------------------------


def _exported() -> list[dict[str, Any]]:
    """Flush the app's own telemetry (spans, metrics and log records) and read its JSONL file."""
    path = telemetry.jsonl_path()
    telemetry.shutdown_telemetry()
    assert path is not None
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _decision_counts(rows: list[dict[str, Any]]) -> dict[tuple[str, str, str, str], int]:
    keys = ("action", "bucket", "method", "transcript_issue")
    points = [r for r in rows if r["kind"] == "metric" and r["name"] == "vi.review.decisions"]
    assert all(set(r["attributes"]) == set(keys) for r in points)  # no text, no ids
    return {tuple(r["attributes"][k] for k in keys): r["value"] for r in points}  # pyright: ignore[reportReturnType]


def test_scenario_the_note_never_reaches_logs_spans_or_metrics(
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    client: TestClient,
    session: Session,
) -> None:
    caplog.set_level(logging.DEBUG)
    journal, article = seed_category(session), seed_category(session, "Article")
    notes = {"accept": NOTE, "change": "NOTE-CHANGE-4711", "discard": "NOTE-DISCARD-4712", "stale": "NOTE-STALE-4713"}
    accepted = _pending(session, journal, bucket=LOW)
    changed = _pending(session, journal, bucket=NEW)
    discarded = _pending(session, journal)
    session.commit()

    assert _decide(client, accepted, "accept", transcript_issue=True, note=notes["accept"]).status_code == 200
    r = _decide(client, changed, "change", category_id=str(article.id), note=notes["change"])
    assert r.status_code == 200
    assert _decide(client, discarded, "discard", transcript_issue=True, note=notes["discard"]).status_code == 200
    stale = _decide(client, discarded, "discard", note=notes["stale"])  # 409: the item was just decided
    assert stale.status_code == 409
    assert notes["stale"] not in stale.text
    refused = _decide(client, accepted, "accept", note="NOTE-LONG-" + "z" * 600)
    assert refused.status_code == 422

    session.expire_all()
    assert {r.note for r in session.scalars(select(Review))} == {notes["accept"], notes["change"], notes["discard"]}

    rows = _exported()
    spans = [r for r in rows if r["kind"] == "span"]
    # the capture is real: SQL spans of these requests are in it, and so is the decision counter
    assert any("INSERT INTO reviews" in json.dumps(r) for r in spans)
    assert _decision_counts(rows) == {
        ("accept", "low", "single", "true"): 1,
        ("change", "new", "single", "false"): 1,
        ("discard", "high", "single", "true"): 1,
    }
    everything = json.dumps(rows) + caplog.text + capsys.readouterr().out
    for text in [*notes.values(), "NOTE-LONG-", "cooper nettys", "Kubernetes"]:
        assert text not in everything


def test_a_database_error_puts_no_statement_parameters_on_the_span(
    client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = _pending(session, seed_category(session))
    session.commit()
    leaked = "NOTE-IN-A-DRIVER-ERROR-9"
    error = OperationalError("INSERT INTO reviews (note) VALUES (%(note)s)", {"note": leaked}, Exception("lost"))
    assert leaked in str(error)  # the thing the handler must keep off the span

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    span = provider.get_tracer("test").start_span("request")
    monkeypatch.setattr(trace, "get_current_span", lambda context=None: span)  # the span the handler records on

    def fail(self: Session) -> None:
        raise error

    with monkeypatch.context() as patched:
        patched.setattr(Session, "commit", fail)
        r = _decide(client, s, "accept", note=leaked)
    span.end()

    assert (r.status_code, r.json()["code"]) == (503, "db_error")
    assert leaked not in r.text
    (finished,) = exporter.get_finished_spans()
    assert finished.attributes is not None
    assert finished.attributes["vi.error_code"] == "db_error"
    assert [(e.name, dict(e.attributes or {})) for e in finished.events] == [
        ("exception", {"exception.type": "OperationalError"})
    ]
    assert leaked not in finished.to_json()
    assert _review_count(session) == 0


# --- flagged items: re-tag, accept as is -----------------------------------------------------------------------------


def test_scenario_accept_without_re_tagging(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    _edit(session, journal, description="v2")
    s = _pending(session, journal, category_version=2)
    _edit(session, journal, description="v3")  # the suggestion is now flagged
    assert client.get(f"/api/review/items/{s.id}").json()["category_edited"] is True
    assert _decide(client, s, "accept").status_code == 200
    (review,) = _reviews_of(session, s)
    assert review.final_category_version == 3  # the category's current version, not the suggestion's
    rec = _rec_of(session, s)
    assert (rec.category_id, rec.category_version) == (journal.id, 3)


def test_the_category_version_is_read_at_decision_time(client: TestClient, session: Session) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    s = _pending(session, journal, bucket=LOW)
    _edit(session, article, description="v2")
    _edit(session, article, description="v3")
    assert _decide(client, s, "change", category_id=str(article.id)).status_code == 200
    (review,) = _reviews_of(session, s)
    assert review.final_category_version == 3


def test_scenario_re_tag_a_flagged_item(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    s = _pending(session, journal)
    _edit(session, journal, description="v2")
    rec = _rec_of(session, s)
    r = client.post(f"/api/review/items/{s.id}/retag")
    assert r.status_code == 200
    body = r.json()
    assert body["queued"] == 1
    session.expire_all()
    (job,) = session.scalars(select(Job)).all()
    assert body["job_ids"] == [job.id]
    assert (job.kind, job.status, job.recording_id, job.transcript_id) == ("tag", "queued", rec.id, s.transcript_id)
    assert _status_of(session, s) == "pending"  # superseded only when the worker stores the new suggestion
    assert client.get(f"/api/review/items/{s.id}").json()["category_edited"] is True
    again = client.post(f"/api/review/items/{s.id}/retag").json()
    assert again == {"queued": 1, "job_ids": [job.id]}  # the active job is reused
    session.expire_all()
    assert session.scalar(select(func.count()).select_from(Job)) == 1


def test_retag_of_a_discarded_recording_is_refused(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session), rec_kw={"discarded_at": datetime.now(UTC)})
    session.commit()
    r = client.post(f"/api/review/items/{s.id}/retag")
    assert (r.status_code, r.json()["code"]) == (409, "stale_status")
    assert "un-discard" in r.json()["message"]
    assert session.scalar(select(func.count()).select_from(Job)) == 0


def test_retag_needs_a_pending_known_item(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session))
    s.status = "reviewed"
    session.commit()
    r = client.post(f"/api/review/items/{s.id}/retag")
    assert (r.status_code, r.json()["code"]) == (409, "stale_status")
    r = client.post(f"/api/review/items/{MISSING}/retag")
    assert (r.status_code, r.json()["code"]) == (404, "not_found")


def test_retag_after_a_failed_job_queues_a_new_one(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session))
    rec = _rec_of(session, s)
    make_job(session, rec, JobKind.tag, JobStatus.failed, error_code="auth_error")
    session.commit()
    body = client.post(f"/api/review/items/{s.id}/retag").json()
    session.expire_all()
    jobs = session.scalars(select(Job).order_by(Job.id)).all()
    assert [j.status for j in jobs] == ["failed", "queued"]
    assert body["job_ids"] == [jobs[1].id]


def test_retag_flagged_queues_one_job_per_flagged_item(client: TestClient, session: Session) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    flagged_high = [_pending(session, journal, bucket=HIGH) for _ in range(2)]
    flagged_low = _pending(session, journal, bucket=LOW)
    on_article = _pending(session, article, bucket=HIGH)  # not edited
    gone = _pending(session, journal, bucket=HIGH, rec_kw={"discarded_at": datetime.now(UTC)})
    decided = _pending(session, journal, bucket=HIGH)
    decided.status = "reviewed"
    session.commit()
    _edit(session, journal, description="v2")

    only_high = client.post("/api/review/retag-flagged", json={"bucket": "high"}).json()
    assert only_high["queued"] == 2  # the discarded recording is left out
    session.expire_all()
    assert {j.transcript_id for j in session.scalars(select(Job))} == {s.transcript_id for s in flagged_high}

    everything = client.post("/api/review/retag-flagged").json()  # no body: every bucket
    assert everything["queued"] == 3  # the two active jobs are reused, one more is queued
    session.expire_all()
    jobs = session.scalars(select(Job)).all()
    assert {j.transcript_id for j in jobs} == {s.transcript_id for s in [*flagged_high, flagged_low]}
    assert {j.transcript_id for j in jobs}.isdisjoint(
        {on_article.transcript_id, gone.transcript_id, decided.transcript_id}
    )
    assert {j.status for j in jobs} == {"queued"}
    assert {s.status for s in (*flagged_high, flagged_low, on_article)} == {"pending"}


def test_retag_flagged_with_nothing_flagged(client: TestClient, session: Session) -> None:
    _pending(session, seed_category(session))
    session.commit()
    for body in ({}, {"bucket": "low"}):
        assert client.post("/api/review/retag-flagged", json=body).json() == {"queued": 0, "job_ids": []}
    assert client.post("/api/review/retag-flagged", json={"bucket": "other"}).status_code == 422
    assert client.post("/api/review/retag-flagged", json={"bucket": "low", "x": 1}).status_code == 422
    assert session.scalar(select(func.count()).select_from(Job)) == 0


# --- bulk accept ---------------------------------------------------------------------------------------------------


def test_scenario_bulk_accept(client: TestClient, session: Session) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    earlier = _pending(session, article, bucket=LOW)  # one single decision, to tell it apart
    stale_category = _pending(session, journal)  # flagged: Journal is edited below
    reviewed_rec = make_recording(session)
    old = make_suggestion(
        session,
        make_transcript(session, reviewed_rec, TranscriptStatus.done),
        SuggestionStatus.reviewed,
        category=journal,
    )
    assign(session, reviewed_rec, old, journal)
    already_reviewed = _pending(session, article, rec=reviewed_rec)  # flagged: its recording has an assignment
    plain = [_pending(session, article) for _ in range(10)]
    session.commit()
    _edit(session, journal, description="v2")
    assert _decide(client, earlier, "accept").status_code == 200

    ids = [s.id for s in (stale_category, already_reviewed, *plain)]  # 12 high items, 2 of them flagged
    r = client.post("/api/review/bulk-accept", json={"ids": [str(i) for i in ids]})
    assert r.status_code == 200
    body = r.json()
    assert (body["accepted"], body["skipped"]) == (10, 2)
    assert sorted(body["accepted_ids"]) == sorted(str(s.id) for s in plain)
    assert sorted(body["skipped_ids"]) == sorted(str(s.id) for s in (stale_category, already_reviewed))

    session.expire_all()
    for s in plain:
        (review,) = _reviews_of(session, s)
        assert (review.method, review.action, review.transcript_issue, review.note) == ("bulk", "accept", False, None)
        assert (review.final_category_id, review.final_category_version, review.reviewer) == (article.id, 1, "local")
        rec = _rec_of(session, s)
        assert (rec.category_id, rec.category_version, rec.assigned_review_id) == (article.id, 1, review.id)
        assert _status_of(session, s) == "reviewed"
    for s in (stale_category, already_reviewed):  # the skipped items are untouched and still pending
        assert _reviews_of(session, s) == []
        assert _status_of(session, s) == "pending"
    assert _rec_of(session, already_reviewed).category_id == journal.id
    # every other review is a single one
    methods = {r.suggestion_id: r.method for r in session.scalars(select(Review))}
    assert methods[earlier.id] == "single"
    assert methods[old.id] == "single"
    assert sorted(methods.values()).count("bulk") == 10


def test_bulk_accept_skipping_everything_is_a_200(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    s = _pending(session, journal)
    _edit(session, journal, description="v2")
    body = client.post("/api/review/bulk-accept", json={"ids": [str(s.id)]}).json()
    assert (body["accepted"], body["skipped"], body["accepted_ids"]) == (0, 1, [])
    assert _review_count(session) == 0


def test_bulk_accept_uses_the_current_category_version_and_deduplicates(client: TestClient, session: Session) -> None:
    article = seed_category(session, "Article")
    s = _pending(session, article)
    session.commit()
    body = client.post("/api/review/bulk-accept", json={"ids": [str(s.id), str(s.id)]}).json()
    assert (body["accepted"], body["skipped"]) == (1, 0)
    assert _review_count(session) == 1


def test_bulk_accept_skips_discarded_recordings_and_unavailable_categories(
    client: TestClient, session: Session
) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    gone = _pending(session, journal, rec_kw={"discarded_at": datetime.now(UTC)})
    off = _pending(session, article)
    ok = _pending(session, journal)
    nothing = make_suggestion(
        session,
        make_transcript(session, make_recording(session), TranscriptStatus.done),
        SuggestionStatus.pending,
        bucket=HIGH,
    )
    session.commit()
    off.best_category_version = 2  # the version a deactivation would have made, so it is not flagged
    article_row = session.get_one(Category, article.id)
    article_row.active, article_row.version = False, 2
    session.commit()
    body = client.post("/api/review/bulk-accept", json={"ids": [str(s.id) for s in (gone, off, ok, nothing)]}).json()
    assert (body["accepted"], body["skipped"]) == (1, 3)
    assert body["accepted_ids"] == [str(ok.id)]


def test_bulk_accept_is_for_the_high_bucket_only(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    high, low = _pending(session, journal, bucket=HIGH), _pending(session, journal, bucket=LOW)
    session.commit()
    r = client.post("/api/review/bulk-accept", json={"ids": [str(high.id), str(low.id)]})
    assert (r.status_code, r.json()["code"], r.json()["field"]) == (422, "validation_error", "ids")
    assert _review_count(session) == 0  # all or nothing


def test_bulk_accept_with_a_stale_id_writes_nothing(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    fresh, done = _pending(session, journal), _pending(session, journal)
    session.commit()
    assert _decide(client, done, "accept").status_code == 200
    r = client.post("/api/review/bulk-accept", json={"ids": [str(fresh.id), str(done.id)]})
    assert (r.status_code, r.json()["code"]) == (409, "stale_status")
    assert _review_count(session) == 1  # only the single accept above
    assert _status_of(session, fresh) == "pending"
    assert _rec_of(session, fresh).category_id is None


def test_bulk_accept_request_errors(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session))
    session.commit()
    r = client.post("/api/review/bulk-accept", json={"ids": [str(s.id), MISSING]})
    assert (r.status_code, r.json()["code"]) == (404, "not_found")
    assert _review_count(session) == 0
    empty = client.post("/api/review/bulk-accept", json={"ids": []})
    assert (empty.status_code, empty.json()["field"]) == (422, "ids")
    assert client.post("/api/review/bulk-accept", json={"ids": ["nope"]}).status_code == 422


def test_bulk_accept_counts_each_review_as_a_bulk_decision(client: TestClient, session: Session) -> None:
    journal = seed_category(session)
    singles = _pending(session, journal, bucket=LOW)
    bulk = [_pending(session, journal) for _ in range(3)]
    session.commit()
    assert _decide(client, singles, "accept", transcript_issue=True, note="x").status_code == 200
    assert client.post("/api/review/bulk-accept", json={"ids": [str(s.id) for s in bulk]}).json()["accepted"] == 3
    assert _decision_counts(_exported()) == {
        ("accept", "low", "single", "true"): 1,
        ("accept", "high", "bulk", "false"): 3,
    }


# --- recording detail ----------------------------------------------------------------------------------------------


def test_recording_detail_lists_suggestions_and_reviews(client: TestClient, session: Session) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    first = _pending(session, journal, bucket=NEW, confidence=0.35, input_sha256="cd" * 32, trace_id="1f" * 16)
    rec = _rec_of(session, first)
    session.commit()
    detail = client.get(f"/api/recordings/{rec.id}").json()
    assert [(s["id"], s["status"], s["bucket"], s["confidence"]) for s in detail["suggestions"]] == [
        (str(first.id), "pending", "new", 0.35)
    ]
    suggestion = detail["suggestions"][0]
    assert (suggestion["best_category_name"], suggestion["best_category_version"]) == ("Journal", 1)
    assert (suggestion["transcript_id"], suggestion["proposed_category"]) == (str(first.transcript_id), PROPOSAL)
    assert (suggestion["classifier_version_id"], suggestion["input_sha256"]) == (
        str(first.classifier_version_id),
        "cd" * 32,
    )
    assert suggestion["trace_id"] == "1f" * 16
    assert detail["reviews"] == []

    assert (
        _decide(client, first, "change", category_id=str(article.id), transcript_issue=True, note="n").status_code
        == 200
    )
    second = _pending(session, journal, rec=_rec_of(session, first), bucket=LOW)
    session.commit()
    detail = client.get(f"/api/recordings/{rec.id}").json()
    assert [(s["id"], s["status"]) for s in detail["suggestions"]] == [
        (str(second.id), "pending"),
        (str(first.id), "reviewed"),
    ]
    assert detail["suggestions"][0]["input_sha256"] is None  # a suggestion stored without a hash: null, not missing
    assert detail["suggestions"][0]["trace_id"] is None
    assert detail["suggestions"][0]["classifier_version_id"] == str(second.classifier_version_id)
    (review,) = detail["reviews"]
    assert (
        review["suggestion_id"],
        review["action"],
        review["final_category_name"],
        review["final_category_version"],
    ) == (
        str(first.id),
        "change",
        "Article",
        1,
    )
    assert (review["reviewer"], review["method"], review["transcript_issue"], review["note"]) == (
        "local",
        "single",
        True,
        "n",
    )
    assert detail["pipeline_stage"] == "tagged"  # a pending suggestion on an assigned recording: "re-review"


def test_reviews_of_a_discard_have_no_category(client: TestClient, session: Session) -> None:
    s = _pending(session, seed_category(session))
    rec = _rec_of(session, s)
    review = make_review(session, s, ReviewAction.discard)
    s.status = "reviewed"
    session.commit()
    (row,) = client.get(f"/api/recordings/{rec.id}").json()["reviews"]
    assert (row["id"], row["final_category_id"], row["final_category_name"], row["final_category_version"]) == (
        str(review.id),
        None,
        None,
        None,
    )


def test_the_decision_response_and_the_recording_detail_describe_a_review_alike(
    client: TestClient, session: Session
) -> None:
    """Both are built by `ReviewSummary.from_review`, so a decision's `review` is the entry the detail lists."""
    journal = seed_category(session)
    cases: list[tuple[str, str | None, dict[str, Any]]] = [
        ("accept", None, {}),
        ("discard", NOTE, {"transcript_issue": True}),
    ]
    for action, note, extra in cases:
        s = _pending(session, journal)
        session.commit()
        r = _decide(client, s, action, note=note, **extra)
        assert r.status_code == 200
        decided = r.json()["review"]
        (listed,) = client.get(f"/api/recordings/{_rec_of(session, s).id}").json()["reviews"]
        assert decided == listed
        assert decided["suggestion_id"] == str(s.id)
        assert (decided["method"], decided["reviewer"], decided["note"]) == ("single", "local", note)
        assert decided["final_category_name"] == ("Journal" if action == "accept" else None)
