# SPDX-License-Identifier: AGPL-3.0-or-later
"""Status enums and error codes (design D18). Columns hold the plain string values."""

from enum import StrEnum


class TransferRunStatus(StrEnum):
    running = "running"
    succeeded = "succeeded"
    partial = "partial"
    failed = "failed"
    aborted = "aborted"


class Trigger(StrEnum):
    auto = "auto"
    cli = "cli"


class CopyOutcome(StrEnum):
    copied = "copied"
    duplicate = "duplicate"
    retried = "retried"
    failed = "failed"


class ArchiveOutcome(StrEnum):
    archived = "archived"
    archive_failed = "archive_failed"
    not_attempted = "not_attempted"


class RecordingStatus(StrEnum):
    discovered = "discovered"
    verified = "verified"
    archived = "archived"
    failed = "failed"


class RecordingOrigin(StrEnum):
    device = "device"
    backfill = "backfill"


class TranscriptStatus(StrEnum):
    running = "running"
    done = "done"
    failed = "failed"
    superseded = "superseded"


class SuggestionStatus(StrEnum):
    pending = "pending"
    reviewed = "reviewed"
    superseded = "superseded"


class Bucket(StrEnum):
    high = "high"
    low = "low"
    new = "new"


class ReviewAction(StrEnum):
    accept = "accept"
    change = "change"
    accept_new = "accept_new"
    reject_new = "reject_new"
    discard = "discard"


class ReviewMethod(StrEnum):
    single = "single"
    bulk = "bulk"


class JobStatus(StrEnum):
    queued = "queued"
    running = "running"
    done = "done"
    failed = "failed"


class JobKind(StrEnum):
    transcribe = "transcribe"
    tag = "tag"


class CategoryOrigin(StrEnum):
    seed = "seed"
    suggested = "suggested"
    human = "human"


class CategoryKind(StrEnum):
    journal = "journal"
    article = "article"
    project = "project"


class TransferState(StrEnum):
    transferring = "transferring"
    archived = "archived"
    archive_pending = "archive_pending"
    not_on_recorder = "not_on_recorder"
    failed = "failed"


class SttState(StrEnum):
    """The worker's speech-to-text state in `worker_status.stt_state` (design D9)."""

    starting = "starting"
    ready = "ready"
    model_missing = "model_missing"
    config_error = "config_error"


class WorkerSeen(StrEnum):
    """`GET /api/health` `worker.state`: seen within `WORKER_STALE_AFTER_S`, seen before that, or never (design D9)."""

    ok = "ok"
    stale = "stale"
    never_seen = "never_seen"


class PipelineStage(StrEnum):
    transferred = "transferred"
    transcribing = "transcribing"
    transcribed = "transcribed"
    tagging = "tagging"
    tagged = "tagged"
    reviewed = "reviewed"
    discarded = "discarded"
    failed = "failed"


class ErrorCode(StrEnum):
    # transfer
    stale_run = "stale_run"
    device_removed = "device_removed"
    io_error = "io_error"
    verify_mismatch = "verify_mismatch"
    archive_error = "archive_error"
    db_error = "db_error"
    # jobs and transcripts
    decode_error = "decode_error"
    lease_expired = "lease_expired"
    model_download_failed = "model_download_failed"  # kept for rows written before the model shipped in the image
    model_missing = "model_missing"
    transcribe_error = "transcribe_error"
    invalid_output = "invalid_output"
    llm_unavailable = "llm_unavailable"
    auth_error = "auth_error"
    # validator (validation_log entries)
    unknown_key = "unknown_key"
    duplicate_alternative = "duplicate_alternative"
    confidence_range = "confidence_range"
    confidence_order = "confidence_order"
    empty_rationale = "empty_rationale"
    reserved_name = "reserved_name"
    duplicate_name = "duplicate_name"
    invalid_kind = "invalid_kind"
    empty_description = "empty_description"
    name_too_long = "name_too_long"
    schema_error = "schema_error"
    # API
    stale_status = "stale_status"
    stale_version = "stale_version"
    category_inactive = "category_inactive"
    not_found = "not_found"
    validation_error = "validation_error"
