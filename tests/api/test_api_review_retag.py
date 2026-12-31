# SPDX-License-Identifier: AGPL-3.0-or-later
"""The review queue around a re-transcription (adopt-fluid-speech-pro, task 4.2; design D4, rows 2, 3 and 16).

The state is set directly in the database: version 2 `superseded` with its files under `_superseded/`, version 3 `done`.
"""

import json
from pathlib import Path
from typing import Any

from db_helpers import assign, make_recording, make_suggestion, make_transcript, seed_category
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from voiceintake.config import Settings
from voiceintake.db.enums import Bucket, SuggestionStatus, TranscriptStatus
from voiceintake.db.models import Recording, Review, TagSuggestion, Transcript

V2_TEXT = "version two words"


def _sidecar(directory: Path, name: str, text: str) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.json"
    path.write_text(json.dumps({"segments": [{"start": 0, "end": 1, "text": text}]}), encoding="utf-8")
    return str(path)


def _retranscribed(session: Session, settings: Settings) -> tuple[Recording, Transcript, Transcript]:
    """Recording R with version 2 `superseded` (files in `_superseded/`) and version 3 `done`."""
    root = Path(settings.TRANSCRIPTS_DIR)
    rec = make_recording(session)
    v2 = make_transcript(
        session,
        rec,
        TranscriptStatus.superseded,
        version=2,
        supersede_reason="model switch: test",
        json_path=_sidecar(root / "_superseded", f"{rec.id}.v2", V2_TEXT),
        md_path=str(root / "_superseded" / f"{rec.id}.v2.md"),
    )
    v3 = make_transcript(
        session, rec, TranscriptStatus.done, version=3, json_path=_sidecar(root, str(rec.id), "version three")
    )
    return rec, v2, v3


def _items(client: TestClient, **params: Any) -> list[dict[str, Any]]:
    r = client.get("/api/review/items", params=params)
    assert r.status_code == 200
    return r.json()["items"]


def test_the_queue_lists_the_note_once_with_the_new_suggestion(
    client: TestClient, session: Session, settings: Settings
) -> None:
    journal = seed_category(session)
    rec, v2, v3 = _retranscribed(session, settings)
    s1 = make_suggestion(session, v2, SuggestionStatus.superseded, category=journal)  # replaced by S2 below
    s2 = make_suggestion(session, v3, SuggestionStatus.pending, category=journal)
    session.commit()
    items = _items(client)
    assert [i["id"] for i in items] == [str(s2.id)]
    assert client.get("/api/review/summary").json()["pending"] == {"high": 1, "low": 0, "new": 0}
    assert s1.status == "superseded"


def test_s1_stays_listed_and_reviewable_with_its_excerpt_from_the_superseded_copy(
    client: TestClient, session: Session, settings: Settings
) -> None:
    """Until S2 exists (or version 3's tag job failed), S1 on the superseded transcript is the note's suggestion."""
    journal = seed_category(session)
    _, v2, _ = _retranscribed(session, settings)
    s1 = make_suggestion(session, v2, SuggestionStatus.pending, category=journal, bucket=Bucket.high)
    session.commit()
    assert [i["id"] for i in _items(client)] == [str(s1.id)]
    detail = client.get(f"/api/review/items/{s1.id}")
    assert detail.status_code == 200
    assert detail.json()["excerpt"] == V2_TEXT[:10]  # the test classifier version's n_chars is 10
    decided = client.post(
        f"/api/review/items/{s1.id}/decision", json={"action": "accept", "expected_status": "pending"}
    )
    assert decided.status_code == 200


def test_a_decision_on_a_superseded_suggestion_is_a_409_and_stores_nothing(
    client: TestClient, session: Session, settings: Settings
) -> None:
    journal = seed_category(session)
    rec, v2, v3 = _retranscribed(session, settings)
    s1 = make_suggestion(session, v2, SuggestionStatus.superseded, category=journal)
    make_suggestion(session, v3, SuggestionStatus.pending, category=journal)
    session.commit()  # S2 superseded S1 behind the reviewer's stale screen
    r = client.post(f"/api/review/items/{s1.id}/decision", json={"action": "accept", "expected_status": "pending"})
    assert (r.status_code, r.json()["code"]) == (409, "stale_status")
    session.expire_all()
    assert session.scalar(select(func.count()).select_from(Review)) == 0
    assert session.get_one(Recording, rec.id).category_id is None


def test_reviewed_while_re_transcribing_gives_a_flagged_s2_and_an_unchanged_assignment(
    client: TestClient, session: Session, settings: Settings
) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    rec, v2, v3 = _retranscribed(session, settings)
    s1 = make_suggestion(session, v2, SuggestionStatus.reviewed, category=journal)
    review = assign(session, rec, s1, journal)
    s2 = make_suggestion(session, v3, SuggestionStatus.pending, category=article)
    session.commit()
    (item,) = _items(client)
    assert item["id"] == str(s2.id)
    assert item["already_reviewed"] is True
    assert item["assignment"]["category_name"] == "Journal"  # "already reviewed as Journal"
    session.expire_all()
    assert session.get_one(Recording, rec.id).assigned_review_id == review.id


def test_bulk_accept_skips_re_tagged_reviewed_notes(client: TestClient, session: Session, settings: Settings) -> None:
    journal, article = seed_category(session), seed_category(session, "Article")
    flagged: list[TagSuggestion] = []
    for _ in range(5):
        rec, v2, v3 = _retranscribed(session, settings)
        old = make_suggestion(session, v2, SuggestionStatus.reviewed, category=journal)
        assign(session, rec, old, journal)
        flagged.append(make_suggestion(session, v3, SuggestionStatus.pending, category=article))
    new = [
        make_suggestion(
            session,
            make_transcript(session, make_recording(session), TranscriptStatus.done),
            SuggestionStatus.pending,
            category=article,
        )
        for _ in range(3)
    ]
    session.commit()
    r = client.post("/api/review/bulk-accept", json={"ids": [str(s.id) for s in (*flagged, *new)]})
    assert r.status_code == 200
    body = r.json()
    assert (body["accepted"], body["skipped"]) == (3, 5)
    assert sorted(body["skipped_ids"]) == sorted(str(s.id) for s in flagged)
