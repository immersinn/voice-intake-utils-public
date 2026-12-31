# SPDX-License-Identifier: AGPL-3.0-or-later
"""Initial schema: every table, constraint, index and the v_recording_status view (design D7).

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from voiceintake.db.views import V_RECORDING_STATUS_SQL

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

RESERVED = ("other", "misc", "miscellaneous", "uncategorized", "uncategorised", "general", "unknown", "none")
UUID7 = sa.text("uuidv7()")
NOW = sa.text("now()")


def _pk() -> sa.Column:
    return sa.Column("id", sa.Uuid, primary_key=True, server_default=UUID7)


def _ts(name: str, *, default: bool = False, nullable: bool = True) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=NOW if default else None, nullable=nullable and not default
    )


def _int0(name: str) -> sa.Column:
    return sa.Column(name, sa.Integer, nullable=False, server_default="0")


def upgrade() -> None:
    op.create_table(
        "transfer_runs",
        _pk(),
        sa.Column("device_label", sa.Text, nullable=False),
        sa.Column("device_id", sa.Text, nullable=False),
        sa.Column("trigger", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        _int0("discovered"),
        _int0("copied"),
        _int0("duplicates"),
        _int0("failed"),
        _int0("archived"),
        _int0("archive_failed"),
        _ts("started_at", default=True),
        _ts("ended_at"),
        sa.Column("error_code", sa.Text),
        sa.Column("trace_id", sa.Text),
    )
    op.create_table(
        "categories",
        _pk(),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("origin", sa.Text, nullable=False),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        _ts("created_at", default=True),
        _ts("updated_at", default=True),
        sa.CheckConstraint(
            "lower(name) NOT IN (" + ", ".join(f"'{n}'" for n in RESERVED) + ")", name="ck_categories_reserved_name"
        ),
    )
    op.create_index("uq_categories_lower_name", "categories", [sa.text("lower(name)")], unique=True)
    op.create_table(
        "category_versions",
        _pk(),
        sa.Column("category_id", sa.Uuid, sa.ForeignKey("categories.id"), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("active", sa.Boolean, nullable=False),
        sa.Column("change_note", sa.Text),
        sa.Column("edited_by", sa.Text, nullable=False),
        _ts("edited_at", default=True),
        sa.UniqueConstraint("category_id", "version", name="uq_category_versions_version"),
    )
    op.create_table(
        "recordings",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("original_name", sa.Text, nullable=False),
        sa.Column("source_folder", sa.Text),
        sa.Column("device_path", sa.Text),
        sa.Column("raw_path", sa.Text, nullable=False),
        _ts("recorded_at"),
        sa.Column("duration_s", sa.Float),
        sa.Column("origin", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        _ts("pulled_at", default=True),
        _ts("verified_at"),
        _ts("archived_at"),
        sa.Column("archive_path", sa.Text),
        sa.Column("archive_error", sa.Text),
        sa.Column("error_code", sa.Text),
        sa.Column("category_id", sa.Uuid, sa.ForeignKey("categories.id")),
        sa.Column("category_version", sa.Integer),
        sa.Column("assigned_review_id", sa.Uuid),
        _ts("assigned_at"),
        _ts("discarded_at"),
        sa.Column("trace_id", sa.Text),
        sa.CheckConstraint("(category_id IS NULL) = (category_version IS NULL)", name="ck_recordings_assignment"),
    )
    op.create_table(
        "transfer_items",
        _pk(),
        sa.Column("run_id", sa.Uuid, sa.ForeignKey("transfer_runs.id"), nullable=False),
        sa.Column("recording_id", sa.Uuid, sa.ForeignKey("recordings.id")),
        sa.Column("device_path", sa.Text, nullable=False),
        sa.Column("archive_path", sa.Text),
        sa.Column("copy_outcome", sa.Text, nullable=False),
        sa.Column("archive_outcome", sa.Text, nullable=False),
        sa.Column("error_code", sa.Text),
        sa.Column("error_message", sa.Text),
        sa.CheckConstraint("recording_id IS NOT NULL OR copy_outcome = 'failed'", name="ck_transfer_items_recording"),
    )
    op.create_index("ix_transfer_items_run_id", "transfer_items", ["run_id"])
    op.create_index("ix_transfer_items_recording_id", "transfer_items", ["recording_id"])
    op.create_table(
        "transcripts",
        _pk(),
        sa.Column("recording_id", sa.Uuid, sa.ForeignKey("recordings.id"), nullable=False),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("engine", sa.Text),
        sa.Column("model_name", sa.Text),
        sa.Column("model_version", sa.Text),
        sa.Column("md_path", sa.Text),
        sa.Column("json_path", sa.Text),
        sa.Column("language", sa.Text),
        sa.Column("processing_s", sa.Float),
        sa.Column("rtf", sa.Float),
        sa.Column("error_code", sa.Text),
        sa.Column("trace_id", sa.Text),
        _ts("created_at", default=True),
    )
    op.create_index("ix_transcripts_recording_id", "transcripts", ["recording_id"])
    op.create_index(
        "uq_transcripts_done", "transcripts", ["recording_id"], unique=True, postgresql_where=sa.text("status = 'done'")
    )
    op.create_index(
        "uq_transcripts_running",
        "transcripts",
        ["recording_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_table(
        "classifier_versions",
        _pk(),
        sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
        sa.Column("provider", sa.Text, nullable=False),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("prompt_template", sa.Text, nullable=False),
        sa.Column("n_chars", sa.Integer, nullable=False),
        sa.Column("schema_version", sa.Integer, nullable=False),
        sa.Column("category_snapshot", JSONB, nullable=False),
        _ts("created_at", default=True),
    )
    op.create_table(
        "tag_suggestions",
        _pk(),
        sa.Column("transcript_id", sa.Uuid, sa.ForeignKey("transcripts.id"), nullable=False),
        sa.Column("classifier_version_id", sa.Uuid, sa.ForeignKey("classifier_versions.id"), nullable=False),
        sa.Column("best_category_id", sa.Uuid, sa.ForeignKey("categories.id")),
        sa.Column("best_category_version", sa.Integer),
        sa.Column("confidence", sa.Float),
        sa.Column("alternatives", JSONB),
        sa.Column("proposed_category", JSONB),
        sa.Column("rationale", sa.Text),
        sa.Column("bucket", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("input_tokens", sa.Integer),
        sa.Column("output_tokens", sa.Integer),
        sa.Column("repair_attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("validation_log", JSONB),
        sa.Column("trace_id", sa.Text),
        _ts("created_at", default=True),
    )
    op.create_index("ix_tag_suggestions_transcript_id", "tag_suggestions", ["transcript_id"])
    op.create_table(
        "reviews",
        _pk(),
        sa.Column("suggestion_id", sa.Uuid, sa.ForeignKey("tag_suggestions.id"), nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("final_category_id", sa.Uuid, sa.ForeignKey("categories.id")),
        sa.Column("final_category_version", sa.Integer),
        sa.Column("reviewer", sa.Text, nullable=False, server_default="local"),
        _ts("reviewed_at", default=True),
        sa.UniqueConstraint("suggestion_id", name="uq_reviews_suggestion"),
    )
    op.create_foreign_key(
        "fk_recordings_assigned_review", "recordings", "reviews", ["assigned_review_id"], ["id"], use_alter=True
    )
    op.create_table(
        "jobs",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("recording_id", sa.Uuid, sa.ForeignKey("recordings.id"), nullable=False),
        sa.Column("transcript_id", sa.Uuid, sa.ForeignKey("transcripts.id")),
        sa.Column("status", sa.Text, nullable=False, server_default="queued"),
        _int0("attempts"),
        sa.Column("max_attempts", sa.Integer, nullable=False, server_default="3"),
        _ts("run_after", default=True),
        _ts("lease_until"),
        sa.Column("error_code", sa.Text),
        sa.Column("last_error", sa.Text),
        sa.Column("trace_id", sa.Text),
        _ts("created_at", default=True),
    )
    op.create_index("ix_jobs_claim", "jobs", ["kind", "status", "run_after"])
    op.create_index("ix_jobs_recording", "jobs", ["recording_id"])
    op.execute(V_RECORDING_STATUS_SQL)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_recording_status")
    op.drop_table("jobs")
    op.drop_constraint("fk_recordings_assigned_review", "recordings", type_="foreignkey")
    op.drop_table("reviews")
    op.drop_table("tag_suggestions")
    op.drop_table("classifier_versions")
    op.drop_table("transcripts")
    op.drop_table("transfer_items")
    op.drop_table("recordings")
    op.drop_table("category_versions")
    op.drop_table("categories")
    op.drop_table("transfer_runs")
