# SPDX-License-Identifier: AGPL-3.0-or-later
import uuid
from typing import Any

import pytest
from db_helpers import make_pending_suggestion, make_recording, make_review, make_transcript, seed_category
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from voiceintake.db.enums import CategoryOrigin, ReviewAction, ReviewMethod, TranscriptStatus
from voiceintake.db.models import Category, Recording, Review, TransferItem, TransferRun


def _category(name: str) -> Category:
    return Category(name=name, kind="journal", description="d", origin=CategoryOrigin.human.value)


@pytest.mark.parametrize("name", ["Other", "misc", "Uncategorised", "NONE"])
def test_reserved_name_rejected(session: Session, name: str) -> None:
    session.add(_category(name))
    with pytest.raises(IntegrityError, match="ck_categories_reserved_name"):
        session.flush()


def test_duplicate_name_case_insensitive(session: Session) -> None:
    session.add(_category("journal"))
    with pytest.raises(IntegrityError, match="uq_categories_lower_name"):
        session.flush()


def test_new_category_gets_uuidv7_and_defaults(session: Session) -> None:
    c = _category("Ideas")
    session.add(c)
    session.flush()
    session.refresh(c)
    assert c.id.version == 7
    assert (c.version, c.active) == (1, True)


def test_two_running_transcripts_rejected(session: Session) -> None:
    rec = make_recording(session)
    make_transcript(session, rec, TranscriptStatus.running)
    with pytest.raises(IntegrityError, match="uq_transcripts_running"):
        make_transcript(session, rec, TranscriptStatus.running)


def test_two_done_transcripts_rejected(session: Session) -> None:
    rec = make_recording(session)
    make_transcript(session, rec, TranscriptStatus.done)
    with pytest.raises(IntegrityError, match="uq_transcripts_done"):
        make_transcript(session, rec, TranscriptStatus.done)


def test_done_plus_failed_plus_superseded_allowed(session: Session) -> None:
    rec = make_recording(session)
    for st in (TranscriptStatus.done, TranscriptStatus.failed, TranscriptStatus.failed, TranscriptStatus.superseded):
        make_transcript(session, rec, st)
    make_transcript(session, rec, TranscriptStatus.running)


def test_assignment_check(session: Session) -> None:
    cat = seed_category(session)
    with pytest.raises(IntegrityError, match="ck_recordings_assignment"):
        make_recording(session, category_id=cat.id)


def test_assignment_both_set_ok(session: Session) -> None:
    cat = seed_category(session)
    rec = make_recording(session, category_id=cat.id, category_version=1)
    assert rec.category_version == 1


def test_sha256_unique(session: Session) -> None:
    make_recording(session, sha256="a" * 64)
    with pytest.raises(IntegrityError):
        make_recording(session, sha256="a" * 64)


def _run(session: Session) -> TransferRun:
    run = TransferRun(device_label="IC", device_id="X", trigger="cli", status="running")
    session.add(run)
    session.flush()
    session.refresh(run)
    return run


def test_transfer_run_defaults(session: Session) -> None:
    run = _run(session)
    assert run.id.version == 7
    assert (run.discovered, run.copied, run.archive_failed) == (0, 0, 0)
    assert run.started_at is not None


def test_transfer_item_check(session: Session) -> None:
    run = _run(session)
    session.add(TransferItem(run_id=run.id, device_path="p", copy_outcome="failed", archive_outcome="not_attempted"))
    session.flush()  # failed without a recording is allowed
    session.add(TransferItem(run_id=run.id, device_path="p", copy_outcome="copied", archive_outcome="not_attempted"))
    with pytest.raises(IntegrityError, match="ck_transfer_items_recording"):
        session.flush()


def test_recording_python_uuid7_id(session: Session) -> None:
    rec = Recording(sha256="b" * 64, size_bytes=1, original_name="n", raw_path="p", origin="device", status="verified")
    session.add(rec)
    session.flush()
    assert rec.id.version == 7
    assert session.scalars(select(Recording.id).where(Recording.id == rec.id)).one() == rec.id
    assert isinstance(rec.id, uuid.UUID)


def test_truncate_resets_between_tests(session: Session) -> None:
    assert session.scalars(select(Recording)).all() == []
    assert len(session.scalars(select(Category)).all()) == 3


def _review(session: Session, **kw: Any) -> Review:
    review = make_review(session, make_pending_suggestion(session, seed_category(session)), ReviewAction.discard, **kw)
    session.refresh(review)
    return review


def test_review_signal_defaults(session: Session) -> None:
    review = _review(session)
    assert (review.method, review.transcript_issue, review.note) == (ReviewMethod.single.value, False, None)


def test_review_signals_stored(session: Session) -> None:
    review = _review(session, method=ReviewMethod.bulk.value, transcript_issue=True, note="mumbled start")
    assert (review.method, review.transcript_issue, review.note) == ("bulk", True, "mumbled start")


@pytest.mark.parametrize("method", [m.value for m in ReviewMethod])
def test_review_method_values_match_check(session: Session, method: str) -> None:
    assert _review(session, method=method).method == method


def test_review_method_check_rejects_unknown(session: Session) -> None:
    with pytest.raises(IntegrityError, match="ck_reviews_method"):
        _review(session, method="batch")


def test_suggestion_input_sha256_nullable(session: Session) -> None:
    suggestion = make_pending_suggestion(session, seed_category(session))
    assert suggestion.input_sha256 is None
    suggestion.input_sha256 = "c" * 64
    session.flush()
    session.refresh(suggestion)
    assert suggestion.input_sha256 == "c" * 64
