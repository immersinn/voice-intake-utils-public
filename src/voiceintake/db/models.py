# SPDX-License-Identifier: AGPL-3.0-or-later
"""SQLAlchemy models for design D7. Status columns are plain text holding the D18 values."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import DateTime

# The catch-all category names nobody may use (no fallback category, ADR-0004). Fixed in code, not configuration: the
# CHECK constraint below, the category service and the classifier validator all read this one tuple (design row 58).
RESERVED_NAMES = ("other", "misc", "miscellaneous", "uncategorized", "uncategorised", "general", "unknown", "none")
_RESERVED_SQL = ", ".join(f"'{n}'" for n in RESERVED_NAMES)

UUID_V7 = text("uuidv7()")
TS = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass


class TransferRun(Base):
    __tablename__ = "transfer_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    device_label: Mapped[str] = mapped_column(Text)
    device_id: Mapped[str] = mapped_column(Text)
    trigger: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    discovered: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    copied: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    duplicates: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    archived: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    archive_failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    started_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(TS)
    error_code: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(Text)


class Recording(Base):
    __tablename__ = "recordings"
    __table_args__ = (
        CheckConstraint("(category_id IS NULL) = (category_version IS NULL)", name="ck_recordings_assignment"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    original_name: Mapped[str] = mapped_column(Text)
    source_folder: Mapped[str | None] = mapped_column(Text)
    device_path: Mapped[str | None] = mapped_column(Text)
    raw_path: Mapped[str] = mapped_column(Text)
    recorded_at: Mapped[datetime | None] = mapped_column(TS)
    duration_s: Mapped[float | None] = mapped_column(Float)
    origin: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    pulled_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    verified_at: Mapped[datetime | None] = mapped_column(TS)
    archived_at: Mapped[datetime | None] = mapped_column(TS)
    archive_path: Mapped[str | None] = mapped_column(Text)
    archive_error: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    category_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("categories.id"))
    category_version: Mapped[int | None] = mapped_column(Integer)
    assigned_review_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("reviews.id", use_alter=True, name="fk_recordings_assigned_review")
    )
    assigned_at: Mapped[datetime | None] = mapped_column(TS)
    discarded_at: Mapped[datetime | None] = mapped_column(TS)
    trace_id: Mapped[str | None] = mapped_column(Text)


class TransferItem(Base):
    __tablename__ = "transfer_items"
    __table_args__ = (
        CheckConstraint("recording_id IS NOT NULL OR copy_outcome = 'failed'", name="ck_transfer_items_recording"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("transfer_runs.id"), index=True)
    recording_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("recordings.id"), index=True)
    device_path: Mapped[str] = mapped_column(Text)
    archive_path: Mapped[str | None] = mapped_column(Text)
    copy_outcome: Mapped[str] = mapped_column(Text)
    archive_outcome: Mapped[str] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)


class Transcript(Base):
    __tablename__ = "transcripts"
    __table_args__ = (
        Index("uq_transcripts_done", "recording_id", unique=True, postgresql_where=text("status = 'done'")),
        Index("uq_transcripts_running", "recording_id", unique=True, postgresql_where=text("status = 'running'")),
        CheckConstraint(
            "(status = 'superseded') = (supersede_reason IS NOT NULL)", name="ck_transcripts_supersede_reason"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    recording_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("recordings.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    status: Mapped[str] = mapped_column(Text)
    engine: Mapped[str | None] = mapped_column(Text)
    model_name: Mapped[str | None] = mapped_column(Text)
    model_version: Mapped[str | None] = mapped_column(Text)
    md_path: Mapped[str | None] = mapped_column(Text)
    json_path: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(Text)
    processing_s: Mapped[float | None] = mapped_column(Float)
    rtf: Mapped[float | None] = mapped_column(Float)
    error_code: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(Text)
    # why a `superseded` row was replaced; set iff status is `superseded`; written by code, never transcript text
    supersede_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class WorkerStatus(Base):
    """One row, keyed `worker`, upserted by the worker (design D9): no transcript text, no paths."""

    __tablename__ = "worker_status"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(TS)
    last_seen_at: Mapped[datetime] = mapped_column(TS)
    stt_model_name: Mapped[str | None] = mapped_column(Text)
    stt_model_version: Mapped[str | None] = mapped_column(Text)
    stt_state: Mapped[str] = mapped_column(Text)


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (
        Index("uq_categories_lower_name", text("lower(name)"), unique=True),
        CheckConstraint(f"lower(name) NOT IN ({_RESERVED_SQL})", name="ck_categories_reserved_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class CategoryVersion(Base):
    __tablename__ = "category_versions"
    __table_args__ = (UniqueConstraint("category_id", "version", name="uq_category_versions_version"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    category_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("categories.id"))
    version: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean)
    change_note: Mapped[str | None] = mapped_column(Text)
    edited_by: Mapped[str] = mapped_column(Text)
    edited_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class ClassifierVersion(Base):
    __tablename__ = "classifier_versions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    provider: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    prompt_template: Mapped[str] = mapped_column(Text)
    n_chars: Mapped[int] = mapped_column(Integer)
    schema_version: Mapped[int] = mapped_column(Integer)
    category_snapshot: Mapped[Any] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class TagSuggestion(Base):
    __tablename__ = "tag_suggestions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    transcript_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("transcripts.id"), index=True)
    classifier_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("classifier_versions.id"))
    best_category_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("categories.id"))
    best_category_version: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[float | None] = mapped_column(Float)
    alternatives: Mapped[Any | None] = mapped_column(JSONB)
    proposed_category: Mapped[Any | None] = mapped_column(JSONB)
    rationale: Mapped[str | None] = mapped_column(Text)
    bucket: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    repair_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    validation_log: Mapped[Any | None] = mapped_column(JSONB)
    input_sha256: Mapped[str | None] = mapped_column(String(64))
    trace_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (
        UniqueConstraint("suggestion_id", name="uq_reviews_suggestion"),
        CheckConstraint("method IN ('single', 'bulk')", name="ck_reviews_method"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    suggestion_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tag_suggestions.id"))
    action: Mapped[str] = mapped_column(Text)
    final_category_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("categories.id"))
    final_category_version: Mapped[int | None] = mapped_column(Integer)
    reviewer: Mapped[str] = mapped_column(Text, default="local", server_default="local")
    method: Mapped[str] = mapped_column(Text, default="single", server_default="single")
    transcript_issue: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    note: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    undone_at: Mapped[datetime | None] = mapped_column(TS)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_claim", "kind", "status", "run_after"),
        Index("ix_jobs_recording", "recording_id"),
        Index(
            "uq_jobs_active",
            "recording_id",
            "kind",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    recording_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("recordings.id"))
    transcript_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("transcripts.id"))
    status: Mapped[str] = mapped_column(Text, default="queued", server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    claim_token: Mapped[uuid.UUID | None] = mapped_column()
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    run_after: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    lease_until: Mapped[datetime | None] = mapped_column(TS)
    error_code: Mapped[str | None] = mapped_column(Text)
    last_error: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
