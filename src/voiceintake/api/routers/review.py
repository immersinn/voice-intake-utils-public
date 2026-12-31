# SPDX-License-Identifier: AGPL-3.0-or-later
"""Review queues: summary, items, item detail, decisions, bulk accept and re-tag (design D12, D14).

Every decision is one transaction that locks the recording (`FOR UPDATE`), then the suggestion, then the category,
so two tabs deciding the same item cannot both win and the review stores the category's version at the moment it
commits. The tag worker takes the recording first and the suggestion second when it supersedes a pending suggestion, so
the API must too: the opposite order lets a re-tag that finishes while a reviewer decides deadlock. A suggestion is
therefore found without a lock first, only to learn its recording, and read again once the locks are held. The API
never calls the classifier: re-tag only queues a `tag` job for the worker.

The review note stays in the database. It is never logged, put on a span or used as a metric attribute, and nothing in
this module logs a request body.
"""

import base64
import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, Query
from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.orm import Session, aliased

from voiceintake import metrics
from voiceintake.api.deps import SessionDep, SettingsDep
from voiceintake.api.errors import ApiError, ErrorBody, not_found
from voiceintake.api.schemas import (
    AlternativeChoice,
    Assignment,
    BucketCounts,
    BulkAcceptRequest,
    BulkAcceptResponse,
    CategoryRef,
    ClassifierRef,
    DecisionRequest,
    DecisionResponse,
    NewCategoryEdit,
    RetagFlaggedRequest,
    RetagResponse,
    ReviewItemDetail,
    ReviewItemList,
    ReviewItemRow,
    ReviewQueueSummary,
    ReviewSummary,
)
from voiceintake.config import Settings
from voiceintake.db import queue
from voiceintake.db.enums import (
    Bucket,
    CategoryOrigin,
    ErrorCode,
    JobKind,
    ReviewAction,
    ReviewMethod,
    SuggestionStatus,
)
from voiceintake.db.models import Category, ClassifierVersion, Recording, Review, TagSuggestion, Transcript
from voiceintake.tagging.categories import create_category, flagged_condition, get_category
from voiceintake.tagging.prompt import excerpt
from voiceintake.transcript_files import TranscriptFileError, lock_for_reading, read_transcript_text

router = APIRouter(tags=["review"])
log = logging.getLogger(__name__)

_NEW_ONLY = (ReviewAction.accept_new, ReviewAction.reject_new)
_NEEDS_CATEGORY = (ReviewAction.change, ReviewAction.reject_new)
_PENDING = SuggestionStatus.pending.value


def _stale(message: str) -> ApiError:
    return ApiError(409, ErrorCode.stale_status.value, message)


def _invalid(message: str, field: str | None) -> ApiError:
    return ApiError(422, ErrorCode.validation_error.value, message, field)


# --- reading the queues ----------------------------------------------------------------------------------------------

_Best = aliased(Category)
_Assigned = aliased(Category)

# A cursor is the sort key of the last item of a page, `[recorded_at | null, pulled_at, suggestion_id]`, as JSON in
# URL-safe base64. Paging by key instead of by offset keeps a page boundary exact while items leave the queue.
Cursor = tuple[datetime | None, datetime, uuid.UUID]


def _encode_cursor(item: ReviewItemRow) -> str:
    key = [item.recorded_at.isoformat() if item.recorded_at else None, item.pulled_at.isoformat(), str(item.id)]
    return base64.urlsafe_b64encode(json.dumps(key).encode()).decode()


def _decode_cursor(cursor: str) -> Cursor:
    try:
        recorded_at, pulled_at, suggestion_id = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        return (
            datetime.fromisoformat(recorded_at) if recorded_at is not None else None,
            datetime.fromisoformat(pulled_at),
            uuid.UUID(suggestion_id),
        )
    except ValueError, TypeError, AttributeError:  # bad base64, JSON, shape, timestamp or id
        raise _invalid("cursor is not valid; use the next_cursor of a previous page", "cursor") from None


def _after(cursor: Cursor) -> ColumnElement[bool]:
    """Rows sorting after `cursor` in (recorded_at nulls last, pulled_at, id) order."""
    recorded_at, pulled_at, suggestion_id = cursor
    later = or_(
        Recording.pulled_at > pulled_at, and_(Recording.pulled_at == pulled_at, TagSuggestion.id > suggestion_id)
    )
    if recorded_at is None:
        return and_(Recording.recorded_at.is_(None), later)
    return or_(
        Recording.recorded_at > recorded_at,
        Recording.recorded_at.is_(None),
        and_(Recording.recorded_at == recorded_at, later),
    )


def _item_query() -> Select[TagSuggestion, Transcript, Recording, Category, Category, bool]:
    return (
        select(TagSuggestion, Transcript, Recording, _Best, _Assigned, flagged_condition().label("category_edited"))
        .join(Transcript, Transcript.id == TagSuggestion.transcript_id)
        .join(Recording, Recording.id == Transcript.recording_id)
        .outerjoin(_Best, _Best.id == TagSuggestion.best_category_id)
        .outerjoin(_Assigned, _Assigned.id == Recording.category_id)
    )


def _assignment(rec: Recording, category: Category | None) -> Assignment | None:
    if rec.category_id is None or rec.category_version is None:
        return None
    return Assignment(
        category_id=rec.category_id,
        category_name=category.name if category else None,
        category_version=rec.category_version,
        assigned_at=rec.assigned_at,
    )


def _row(
    suggestion: TagSuggestion,
    transcript: Transcript,
    rec: Recording,
    best: Category | None,
    assigned: Category | None,
    edited: bool,
) -> ReviewItemRow:
    return ReviewItemRow(
        id=suggestion.id,
        recording_id=rec.id,
        transcript_id=transcript.id,
        original_name=rec.original_name,
        source_folder=rec.source_folder,
        recorded_at=rec.recorded_at,
        pulled_at=rec.pulled_at,
        discarded_at=rec.discarded_at,
        bucket=suggestion.bucket,
        status=suggestion.status,
        confidence=suggestion.confidence,
        best_category_id=suggestion.best_category_id,
        best_category_name=best.name if best else None,
        best_category_version=suggestion.best_category_version,
        best_category_current_version=best.version if best else None,
        best_category_active=best.active if best else None,
        category_edited=edited,
        already_reviewed=rec.category_id is not None,
        assignment=_assignment(rec, assigned),
        proposed_category=suggestion.proposed_category,
        created_at=suggestion.created_at,
    )


def _counts(session: Session, *conditions: ColumnElement[bool]) -> BucketCounts:
    found = dict(
        session.execute(
            select(TagSuggestion.bucket, func.count()).where(*conditions).group_by(TagSuggestion.bucket)
        ).all()
    )
    return BucketCounts(**{bucket.value: found.get(bucket.value, 0) for bucket in Bucket})


@router.get("/review/summary")
def get_review_summary(session: SessionDep) -> ReviewQueueSummary:
    return ReviewQueueSummary(
        pending=_counts(session, TagSuggestion.status == _PENDING), flagged=_counts(session, flagged_condition())
    )


@router.get("/review/items", responses={422: {"model": ErrorBody}})
def list_review_items(
    session: SessionDep,
    bucket: Bucket | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ReviewItemList:
    """Pending items, `recorded_at` ascending (no date last), then `pulled_at`, then id."""
    conditions: list[ColumnElement[bool]] = [TagSuggestion.status == _PENDING]
    if bucket is not None:
        conditions.append(TagSuggestion.bucket == bucket.value)
    total = session.scalar(select(func.count()).select_from(TagSuggestion).where(*conditions))
    page = list(conditions)
    if cursor is not None:
        page.append(_after(_decode_cursor(cursor)))
    stmt = (
        _item_query()
        .where(*page)
        .order_by(Recording.recorded_at.asc().nulls_last(), Recording.pulled_at.asc(), TagSuggestion.id.asc())
        .limit(limit + 1)
    )
    rows = [_row(*found) for found in session.execute(stmt).all()]
    more = len(rows) > limit
    items = rows[:limit]
    return ReviewItemList(items=items, total=total or 0, next_cursor=_encode_cursor(items[-1]) if more else None)


def _read_excerpt(settings: Settings, transcript: Transcript, n_chars: int) -> str | None:
    """Exactly what the classifier saw: the first `n_chars` of the transcript text. None if the sidecar is unusable."""
    try:
        return excerpt(read_transcript_text(settings.TRANSCRIPTS_DIR, transcript.json_path), n_chars)
    except TranscriptFileError as exc:
        # the message names the problem and never holds transcript text; a read error also logs its OS error
        log.warning("transcript %s: %s", transcript.id, exc, exc_info=exc.__cause__ is not None)
        return None


def _alternatives(session: Session, stored: Any) -> list[AlternativeChoice]:
    choices = [alt for alt in stored or [] if isinstance(alt, dict)]
    ids = {uuid.UUID(str(alt["category_id"])) for alt in choices}
    names = dict(session.execute(select(Category.id, Category.name).where(Category.id.in_(ids))).all())
    return [
        AlternativeChoice(
            category_id=uuid.UUID(str(alt["category_id"])),
            category_name=names.get(uuid.UUID(str(alt["category_id"]))),
            category_version=alt["category_version"],
            confidence=alt["confidence"],
        )
        for alt in choices
    ]


@router.get("/review/items/{suggestion_id}", responses={404: {"model": ErrorBody}})
def get_review_item(suggestion_id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> ReviewItemDetail:
    """One suggestion in any status, so a view that went stale can show what happened to it."""
    found = session.execute(_item_query().where(TagSuggestion.id == suggestion_id)).first()
    if found is None:
        raise not_found("review item")
    suggestion, transcript, rec, *_ = found
    classifier = session.get_one(ClassifierVersion, suggestion.classifier_version_id)
    transcript = lock_for_reading(session, transcript)  # waits for a re-transcription moving the files
    return ReviewItemDetail(
        **_row(*found).model_dump(),
        rationale=suggestion.rationale,
        alternatives=_alternatives(session, suggestion.alternatives),
        excerpt=_read_excerpt(settings, transcript, classifier.n_chars),
        classifier_version=ClassifierRef.model_validate(classifier),
        classifier_version_id=classifier.id,
        input_sha256=suggestion.input_sha256,
        duration_s=rec.duration_s,
        transcript_url=f"/api/transcripts/{transcript.id}",
        audio_url=f"/api/recordings/{rec.id}/audio",
    )


# --- decisions -------------------------------------------------------------------------------------------------------


def _check_shape(body: DecisionRequest) -> None:
    """The fields an action needs and the ones it must not carry; independent of the stored state."""
    if body.action in _NEEDS_CATEGORY:
        if body.category_id is None:
            raise _invalid(f"category_id is required for action {body.action.value}", "category_id")
    elif body.category_id is not None:
        raise _invalid(f"category_id is not used by action {body.action.value}", "category_id")
    if body.new_category is not None and body.action is not ReviewAction.accept_new:
        raise _invalid(f"new_category is not used by action {body.action.value}", "new_category")


def _require_active(category: Category, field: str | None) -> Category:
    if not category.active:
        raise ApiError(
            422,
            ErrorCode.category_inactive.value,
            f"category {category.name!r} is inactive; activate it or choose another",
            field,
        )
    return category


def _pick(override: str | None, proposed: object) -> str:
    """A reviewer's edit of a proposed category's field, or the proposal's value when the edit leaves it out."""
    return override if override is not None else str(proposed or "")


def _final_category(
    session: Session, body: DecisionRequest, suggestion: TagSuggestion, settings: Settings
) -> Category | None:
    """The category a decision assigns (None for discard), locked so its version cannot change before the commit."""
    action = body.action
    if action in _NEW_ONLY and suggestion.bucket != Bucket.new.value:
        raise _invalid(f"{action.value} applies to the new bucket only", "action")
    if action is ReviewAction.discard:
        return None
    if action is ReviewAction.accept:
        if suggestion.best_category_id is None:
            raise _invalid("the suggestion has no category to accept", "action")
        return _require_active(get_category(session, suggestion.best_category_id, for_update=True), None)
    if action is ReviewAction.accept_new:
        edit = body.new_category or NewCategoryEdit()
        proposal: dict[str, Any] = suggestion.proposed_category or {}
        return create_category(
            session,
            name=_pick(edit.name, proposal.get("name")),
            kind=_pick(edit.kind, proposal.get("kind")),
            description=_pick(edit.description, proposal.get("description")),
            origin=CategoryOrigin.suggested,
            edited_by=settings.REVIEWER_NAME,
        )
    category_id = cast(uuid.UUID, body.category_id)  # `change` and `reject_new`: _check_shape made sure it is set
    return _require_active(get_category(session, category_id, for_update=True), "category_id")


def _store_review(
    session: Session,
    suggestion: TagSuggestion,
    rec: Recording,
    category: Category | None,
    *,
    action: ReviewAction,
    method: ReviewMethod,
    transcript_issue: bool,
    note: str | None,
    reviewer: str,
    now: datetime,
) -> Review:
    """The review row, the suggestion's `reviewed` status and the recording's assignment (cleared by a discard)."""
    review = Review(
        suggestion_id=suggestion.id,
        action=action.value,
        final_category_id=category.id if category else None,
        final_category_version=category.version if category else None,
        reviewer=reviewer,
        method=method.value,
        transcript_issue=transcript_issue,
        note=note,
        reviewed_at=now,
    )
    session.add(review)
    session.flush()
    suggestion.status = SuggestionStatus.reviewed.value
    if category is None:
        rec.category_id = rec.category_version = rec.assigned_review_id = rec.assigned_at = None
        rec.discarded_at = rec.discarded_at or now
    else:
        rec.category_id, rec.category_version = category.id, category.version
        rec.assigned_review_id, rec.assigned_at = review.id, now
    return review


def _count_decision(
    action: ReviewAction, bucket: str, method: ReviewMethod, transcript_issue: bool, n: int = 1
) -> None:
    # Attributes are the four enum-like values of design D18; never the note, an id or any text.
    metrics.review_decisions.add(
        n,
        {
            "action": action.value,
            "bucket": bucket,
            "method": method.value,
            "transcript_issue": "true" if transcript_issue else "false",
        },
    )


@router.post(
    "/review/items/{suggestion_id}/decision",
    responses={404: {"model": ErrorBody}, 409: {"model": ErrorBody}, 422: {"model": ErrorBody}},
)
def decide_review_item(
    suggestion_id: uuid.UUID, body: DecisionRequest, session: SessionDep, settings: SettingsDep
) -> DecisionResponse:
    _check_shape(body)
    # lock order: the recording, then the suggestion (as the worker does); the suggestion is re-read under its lock
    recording_id = session.scalar(
        select(Transcript.recording_id)
        .join(TagSuggestion, TagSuggestion.transcript_id == Transcript.id)
        .where(TagSuggestion.id == suggestion_id)
    )
    if recording_id is None:
        raise not_found("review item")
    rec = session.get_one(Recording, recording_id, with_for_update=True, populate_existing=True)
    suggestion = session.get(TagSuggestion, suggestion_id, with_for_update=True, populate_existing=True)
    if suggestion is None:  # pragma: no cover -- suggestions are never deleted; defensive
        raise not_found("review item")
    if body.expected_status.value != suggestion.status:
        raise _stale(f"suggestion is {suggestion.status}, not {body.expected_status.value}; reload it")
    if suggestion.status != _PENDING:
        raise _stale(f"suggestion is already {suggestion.status}")
    if rec.discarded_at is not None and body.action is not ReviewAction.discard:
        raise _stale("the recording is discarded; un-discard it first, or discard this item to clear it")

    category = _final_category(session, body, suggestion, settings)
    now = datetime.now(UTC)
    review = _store_review(
        session,
        suggestion,
        rec,
        category,
        action=body.action,
        method=ReviewMethod.single,
        transcript_issue=body.transcript_issue,
        note=body.note,
        reviewer=settings.REVIEWER_NAME,
        now=now,
    )
    session.commit()
    _count_decision(body.action, suggestion.bucket, ReviewMethod.single, body.transcript_issue)
    return DecisionResponse(
        review=ReviewSummary.from_review(review, category.name if category else None),
        final_category=CategoryRef.model_validate(category) if category else None,
        assignment=_assignment(rec, category),
        discarded_at=rec.discarded_at,
    )


@router.post(
    "/review/bulk-accept",
    responses={404: {"model": ErrorBody}, 409: {"model": ErrorBody}, 422: {"model": ErrorBody}},
)
def bulk_accept_review_items(body: BulkAcceptRequest, session: SessionDep, settings: SettingsDep) -> BulkAcceptResponse:
    """Accept high-confidence suggestions as suggested, all or none. Flagged items are skipped, not failed."""
    ids = list(dict.fromkeys(body.ids))
    # Lock order, as in a single decision and the worker: the recordings (by id), then the suggestions (by id), then
    # the categories (by id). The suggestions are first read without a lock, only to learn their recordings.
    recording_of = dict(
        session.execute(
            select(TagSuggestion.id, Transcript.recording_id)
            .join(Transcript, Transcript.id == TagSuggestion.transcript_id)
            .where(TagSuggestion.id.in_(ids))
        ).all()
    )
    if len(recording_of) != len(ids):
        raise not_found("review item")
    recordings = {
        r.id: r
        for r in session.scalars(
            select(Recording)
            .where(Recording.id.in_(set(recording_of.values())))
            .order_by(Recording.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    suggestions = {
        s.id: s
        for s in session.scalars(
            select(TagSuggestion)
            .where(TagSuggestion.id.in_(ids))
            .order_by(TagSuggestion.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    if len(suggestions) != len(ids):  # pragma: no cover -- suggestions are never deleted; defensive
        raise not_found("review item")
    if any(s.bucket != Bucket.high.value for s in suggestions.values()):
        raise _invalid("bulk accept applies to the high bucket only", "ids")
    if any(s.status != _PENDING for s in suggestions.values()):
        raise _stale("an item is no longer pending; reload the queue")

    categories = {
        c.id: c
        for c in session.scalars(
            select(Category)
            .where(Category.id.in_({s.best_category_id for s in suggestions.values() if s.best_category_id}))
            .order_by(Category.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    flagged = set(session.scalars(select(TagSuggestion.id).where(TagSuggestion.id.in_(ids), flagged_condition())))

    now = datetime.now(UTC)
    accepted: list[uuid.UUID] = []
    skipped: list[uuid.UUID] = []
    for suggestion_id in ids:
        suggestion = suggestions[suggestion_id]
        rec = recordings[recording_of[suggestion_id]]
        category = categories.get(suggestion.best_category_id) if suggestion.best_category_id else None
        reviewed_already = rec.category_id is not None or rec.discarded_at is not None
        if suggestion.id in flagged or reviewed_already or category is None or not category.active:
            skipped.append(suggestion_id)
            continue
        _store_review(
            session,
            suggestion,
            rec,
            category,
            action=ReviewAction.accept,
            method=ReviewMethod.bulk,
            transcript_issue=False,
            note=None,
            reviewer=settings.REVIEWER_NAME,
            now=now,
        )
        accepted.append(suggestion_id)
    session.commit()
    if accepted:
        _count_decision(ReviewAction.accept, Bucket.high.value, ReviewMethod.bulk, False, len(accepted))
    return BulkAcceptResponse(accepted=len(accepted), skipped=len(skipped), accepted_ids=accepted, skipped_ids=skipped)


# --- re-tagging ------------------------------------------------------------------------------------------------------


@router.post(
    "/review/items/{suggestion_id}/retag",
    responses={404: {"model": ErrorBody}, 409: {"model": ErrorBody}},
)
def retag_review_item(suggestion_id: uuid.UUID, session: SessionDep) -> RetagResponse:
    """Queue a `tag` job for the item's transcript. The suggestion stays pending until the worker stores a new one."""
    suggestion = session.get(TagSuggestion, suggestion_id)
    if suggestion is None:
        raise not_found("review item")
    if suggestion.status != _PENDING:
        raise _stale(f"suggestion is {suggestion.status}; only a pending suggestion can be re-tagged")
    transcript = session.get_one(Transcript, suggestion.transcript_id)
    rec = session.get_one(Recording, transcript.recording_id)
    if rec.discarded_at is not None:
        raise _stale("the recording is discarded and excluded from re-tagging; un-discard it first")
    job = queue.enqueue(session, JobKind.tag, rec.id, transcript_id=transcript.id)
    session.commit()
    return RetagResponse(queued=1, job_ids=[job.id])


@router.post("/review/retag-flagged")
def retag_flagged_review_items(session: SessionDep, body: RetagFlaggedRequest | None = None) -> RetagResponse:
    """Queue a `tag` job for every flagged pending item (of one bucket, if given); discarded recordings are left out."""
    stmt = (
        select(Transcript.id, Transcript.recording_id)
        .select_from(TagSuggestion)
        .join(Transcript, Transcript.id == TagSuggestion.transcript_id)
        .join(Recording, Recording.id == Transcript.recording_id)
        .where(flagged_condition(), Recording.discarded_at.is_(None))
        .order_by(TagSuggestion.id)
    )
    if body is not None and body.bucket is not None:
        stmt = stmt.where(TagSuggestion.bucket == body.bucket.value)
    jobs = [
        queue.enqueue(session, JobKind.tag, recording_id, transcript_id=transcript_id).id
        for transcript_id, recording_id in session.execute(stmt).all()
    ]
    session.commit()
    job_ids = list(dict.fromkeys(jobs))
    return RetagResponse(queued=len(job_ids), job_ids=job_ids)
