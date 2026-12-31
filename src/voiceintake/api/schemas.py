# SPDX-License-Identifier: AGPL-3.0-or-later
"""Response and request models. They define the OpenAPI schema the UI client is generated from."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from voiceintake.db.enums import Bucket, CategoryKind, JobKind, ReviewAction, SuggestionStatus
from voiceintake.db.models import Review
from voiceintake.stats import Stats

__all__ = [
    "AlternativeChoice",
    "Assignment",
    "BucketCounts",
    "BulkAcceptRequest",
    "BulkAcceptResponse",
    "CategoryCreate",
    "CategoryEditResult",
    "CategoryList",
    "CategoryPatch",
    "CategoryRef",
    "CategoryRow",
    "CategorySnapshotItem",
    "CategoryVersionList",
    "CategoryVersionRow",
    "ClassifierRef",
    "ClassifierVersionList",
    "ClassifierVersionRow",
    "DecisionRequest",
    "DecisionResponse",
    "HealthResponse",
    "WorkerHealth",
    "JobRow",
    "JobSummary",
    "NewCategoryEdit",
    "ProposedCategory",
    "RecordingDetail",
    "RecordingList",
    "RecordingRow",
    "RetagFlaggedRequest",
    "RetagResponse",
    "RetryRequest",
    "ReviewItemDetail",
    "ReviewItemList",
    "ReviewItemRow",
    "ReviewQueueSummary",
    "ReviewSummary",
    "Stats",
    "SuggestionSummary",
    "TimelineEvent",
    "TranscriptDetail",
    "TranscriptSegment",
    "TranscriptSummary",
    "TransferItemRow",
    "TransferList",
    "TransferRunDetail",
    "TransferRunRow",
]

NOTE_MAX_LENGTH = 500


class _Model(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class WorkerHealth(_Model):
    state: str = Field(description="`ok` (seen within 11 minutes), `stale` or `never_seen`")
    last_seen_at: datetime | None
    stt_model_name: str | None
    stt_model_version: str | None
    stt_state: str | None = Field(
        description="`starting`, `ready`, `model_missing` or `config_error`; null when never seen"
    )


class HealthResponse(_Model):
    db: str = Field(description="`ok` or `error`")
    llm_key_configured: bool
    worker: WorkerHealth | None = Field(description="null when the database probe failed")


class JobSummary(_Model):
    id: int
    kind: str
    status: str
    attempts: int
    error_code: str | None
    last_error: str | None
    trace_id: str | None


class JobRow(JobSummary):
    recording_id: uuid.UUID
    max_attempts: int
    run_after: datetime
    created_at: datetime


class Assignment(_Model):
    category_id: uuid.UUID
    category_name: str | None
    category_version: int
    assigned_at: datetime | None


class RecordingRow(_Model):
    id: uuid.UUID
    original_name: str
    source_folder: str | None
    device_path: str | None
    archive_path: str | None
    raw_path: str
    recorded_at: datetime | None
    pulled_at: datetime
    verified_at: datetime | None
    archived_at: datetime | None
    discarded_at: datetime | None
    size_bytes: int
    duration_s: float | None
    origin: str
    status: str
    transfer_state: str
    pipeline_stage: str
    error_code: str | None
    error_message: str | None
    archive_error: str | None
    trace_id: str | None
    latest_job: JobSummary | None
    done_transcript_id: uuid.UUID | None
    pending_suggestion_id: uuid.UUID | None
    assignment: Assignment | None


class RecordingList(_Model):
    items: list[RecordingRow]
    total: int


class TimelineEvent(_Model):
    at: datetime
    event: str
    detail: str | None = None
    error_code: str | None = None


class TransferItemRow(_Model):
    id: uuid.UUID
    run_id: uuid.UUID
    recording_id: uuid.UUID | None
    recording_original_name: str | None = None
    device_path: str
    archive_path: str | None
    copy_outcome: str
    archive_outcome: str
    error_code: str | None
    error_message: str | None


class TranscriptSummary(_Model):
    id: uuid.UUID
    status: str
    created_at: datetime
    version: int
    engine: str | None = None
    model_name: str | None = None
    language: str | None = None
    rtf: float | None = None
    error_code: str | None = None


class TranscriptSegment(BaseModel):
    start: float
    end: float
    text: str


class TranscriptDetail(TranscriptSummary):
    recording_id: uuid.UUID
    model_version: str | None = None
    processing_s: float | None = None
    trace_id: str | None = None
    md_path: str | None = None
    json_path: str | None = None
    duration_s: float | None = None
    segments: list[TranscriptSegment]


class ProposedCategory(_Model):
    """A new category the classifier proposed (stored on the suggestion; nothing is created until a human accepts)."""

    name: str
    kind: str
    description: str
    rationale: str


class SuggestionSummary(_Model):
    """One tag suggestion of the recording. Every field is always sent; the ones after `created_at` have defaults only
    so that the generated client's older UI fixtures still typecheck (task 9.3 can make them required)."""

    id: uuid.UUID
    status: str
    created_at: datetime
    transcript_id: uuid.UUID | None = None
    bucket: str | None = None
    confidence: float | None = None
    best_category_id: uuid.UUID | None = None
    best_category_name: str | None = None
    best_category_version: int | None = None
    proposed_category: ProposedCategory | None = None
    classifier_version_id: uuid.UUID | None = Field(
        default=None, description="The classifier version that produced it (`GET /classifier-versions`)"
    )
    input_sha256: str | None = Field(
        default=None,
        description="sha256 of the first model call's messages: rebuild them from the classifier version to check it",
    )
    trace_id: str | None = Field(default=None, description="Trace of the `tag` job run that stored it")


class ReviewSummary(_Model):
    """One review of the recording, and the review in a decision response. Every field is always sent (the category
    ones are null for a discard); the ones after `reviewed_at` have defaults only so that the generated client's older
    UI fixtures still typecheck (task 9.3 can make them required)."""

    id: uuid.UUID
    action: str
    reviewed_at: datetime
    suggestion_id: uuid.UUID | None = None
    final_category_id: uuid.UUID | None = None
    final_category_name: str | None = None
    final_category_version: int | None = None
    reviewer: str | None = None
    method: str | None = Field(default=None, description="`single` or `bulk`")
    transcript_issue: bool | None = None
    note: str | None = None
    undone_at: datetime | None = Field(
        default=None, description="Set on a discard review when the recording was un-discarded"
    )

    @classmethod
    def from_review(cls, review: Review, final_category_name: str | None) -> ReviewSummary:
        """The summary of a stored review; `final_category_name` is the name of its final category (None for a discard).
        The one place the fields are copied, for the decision response and the recording detail alike."""
        return cls(
            id=review.id,
            action=review.action,
            reviewed_at=review.reviewed_at,
            suggestion_id=review.suggestion_id,
            final_category_id=review.final_category_id,
            final_category_name=final_category_name,
            final_category_version=review.final_category_version,
            reviewer=review.reviewer,
            method=review.method,
            transcript_issue=review.transcript_issue,
            note=review.note,
            undone_at=review.undone_at,
        )


class RecordingDetail(RecordingRow):
    timeline: list[TimelineEvent]
    transfer_items: list[TransferItemRow]
    transcripts: list[TranscriptSummary]
    suggestions: list[SuggestionSummary]
    reviews: list[ReviewSummary]


class RetryRequest(BaseModel):
    stage: JobKind


class TransferRunRow(_Model):
    id: uuid.UUID
    device_label: str
    device_id: str
    trigger: str
    status: str
    discovered: int
    copied: int
    duplicates: int
    failed: int
    archived: int
    archive_failed: int
    started_at: datetime
    ended_at: datetime | None
    error_code: str | None
    trace_id: str | None


class TransferList(_Model):
    items: list[TransferRunRow]


class TransferRunDetail(TransferRunRow):
    items: list[TransferItemRow]


class _Request(BaseModel):
    """Request bodies reject fields they do not define, so a misspelt field is a 422 and not silently ignored."""

    model_config = ConfigDict(extra="forbid")


# --- review (design D12, D14) ----------------------------------------------------------------------------------------


class BucketCounts(_Model):
    high: int
    low: int
    new: int


class ReviewQueueSummary(_Model):
    pending: BucketCounts = Field(description="Pending suggestions per bucket")
    flagged: BucketCounts = Field(description="Of those, the ones whose category was edited since the suggestion")


class AlternativeChoice(_Model):
    category_id: uuid.UUID
    category_name: str | None
    category_version: int
    confidence: float


class ReviewItemRow(_Model):
    """A suggestion in a review queue. `id` is the suggestion id (the review item id)."""

    id: uuid.UUID
    recording_id: uuid.UUID
    transcript_id: uuid.UUID
    original_name: str
    source_folder: str | None
    recorded_at: datetime | None
    pulled_at: datetime
    discarded_at: datetime | None
    bucket: str
    status: str
    confidence: float | None
    best_category_id: uuid.UUID | None
    best_category_name: str | None
    best_category_version: int | None = Field(description="The version the classifier saw")
    best_category_current_version: int | None
    best_category_active: bool | None
    category_edited: bool = Field(description='"category edited since this suggestion" (pending items only)')
    already_reviewed: bool = Field(description="The recording already has a category assignment")
    assignment: Assignment | None
    proposed_category: ProposedCategory | None
    created_at: datetime


class ReviewItemList(_Model):
    items: list[ReviewItemRow]
    total: int = Field(description="Pending items matching the bucket filter, all pages")
    next_cursor: str | None = Field(description="Pass as `cursor` for the next page; null on the last page")


class ClassifierRef(_Model):
    id: uuid.UUID
    provider: str
    model: str
    n_chars: int
    schema_version: int
    created_at: datetime


class ReviewItemDetail(ReviewItemRow):
    rationale: str | None
    alternatives: list[AlternativeChoice]
    excerpt: str | None = Field(
        description="The first `n_chars` of the transcript, exactly what the classifier saw; null if the file is gone"
    )
    classifier_version: ClassifierRef
    classifier_version_id: uuid.UUID | None = Field(
        default=None, description="Same as `classifier_version.id`; named as on the recording's suggestions"
    )
    input_sha256: str | None = Field(
        default=None,
        description="sha256 of the first model call's messages: rebuild them from the classifier version to check it",
    )
    duration_s: float | None
    transcript_url: str
    audio_url: str


class NewCategoryEdit(_Request):
    """Edits to a proposed category before it is accepted; a field left out keeps the proposal's value."""

    name: str | None = None
    kind: CategoryKind | None = None
    description: str | None = None


class DecisionRequest(_Request):
    action: ReviewAction
    expected_status: SuggestionStatus = Field(description="The status the reviewer saw; a mismatch is a 409")
    category_id: uuid.UUID | None = Field(default=None, description="Required for `change` and `reject_new`")
    new_category: NewCategoryEdit | None = Field(default=None, description="Only for `accept_new`")
    transcript_issue: bool = False
    note: str | None = Field(
        default=None,
        description=f"Trimmed; blank is stored as null; at most {NOTE_MAX_LENGTH} characters. Never logged or traced.",
    )

    @field_validator("note")
    @classmethod
    def _tidy_note(cls, note: str | None) -> str | None:
        note = (note or "").strip()
        if len(note) > NOTE_MAX_LENGTH:
            raise ValueError(f"note must be at most {NOTE_MAX_LENGTH} characters long")
        return note or None


class CategoryRef(_Model):
    id: uuid.UUID
    name: str
    kind: str
    origin: str
    active: bool
    version: int


class DecisionResponse(_Model):
    review: ReviewSummary
    final_category: CategoryRef | None = Field(description="Null for `discard`")
    assignment: Assignment | None = Field(description="The recording's assignment after the decision; null for discard")
    discarded_at: datetime | None


class BulkAcceptRequest(_Request):
    ids: list[uuid.UUID] = Field(min_length=1, description="Suggestion ids; every one must be pending and in `high`")


class BulkAcceptResponse(_Model):
    accepted: int
    skipped: int
    accepted_ids: list[uuid.UUID]
    skipped_ids: list[uuid.UUID] = Field(
        description="Flagged (category edited or already reviewed), discarded, or without an active category"
    )


class RetagFlaggedRequest(_Request):
    bucket: Bucket | None = None


class RetagResponse(_Model):
    queued: int = Field(description="Tag jobs now queued or running for the items (an item's active job is reused)")
    job_ids: list[int]


# --- categories (design D7, D14) -------------------------------------------------------------------------------------


class CategoryRow(_Model):
    id: uuid.UUID
    name: str
    kind: str
    description: str
    origin: str
    active: bool
    version: int
    created_at: datetime
    updated_at: datetime
    usage_count: int = Field(description="Recordings currently assigned to the category")
    flagged_count: int = Field(description="Pending suggestions flagged because the category was edited")


class CategoryList(_Model):
    items: list[CategoryRow]


class CategoryCreate(_Request):
    name: str
    kind: CategoryKind
    description: str
    change_note: str | None = None


class CategoryPatch(_Request):
    """A field left out (or null) is not changed. `expected_version` is the version the editor was looking at."""

    expected_version: int = Field(ge=1)
    name: str | None = None
    description: str | None = None
    kind: CategoryKind | None = None
    active: bool | None = None
    change_note: str | None = None


class CategoryEditResult(_Model):
    category: CategoryRow
    changed: bool = Field(description="False for a save that changed nothing: no new version, no history row")
    flagged: int = Field(description="Pending suggestions of this category now flagged as edited")


class CategoryVersionRow(_Model):
    category_id: uuid.UUID
    version: int
    name: str
    kind: str
    description: str
    active: bool
    change_note: str | None
    edited_by: str
    edited_at: datetime


class CategoryVersionList(_Model):
    items: list[CategoryVersionRow] = Field(description="Oldest version first")


class CategorySnapshotItem(_Model):
    key: str
    category_id: uuid.UUID
    version: int
    name: str
    kind: str
    description: str


class ClassifierVersionRow(ClassifierRef):
    fingerprint: str
    category_snapshot: list[CategorySnapshotItem]
    prompt_template: str = Field(description="The stored template; `render_messages` fills it in")


class ClassifierVersionList(_Model):
    items: list[ClassifierVersionRow] = Field(description="Newest first")
