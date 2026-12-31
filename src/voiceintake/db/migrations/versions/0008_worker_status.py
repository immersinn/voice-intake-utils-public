# SPDX-License-Identifier: AGPL-3.0-or-later
"""The worker's status row (adopt-fluid-speech-pro, design D9, task 1.8).

Creates `worker_status`: one row keyed `worker`, upserted by the worker. Holds when it started, when it was last seen,
the model identity it runs and its speech-to-text state. No transcript text and no paths.
The downgrade drops the table.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "worker_status",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stt_model_name", sa.Text),
        sa.Column("stt_model_version", sa.Text),
        sa.Column("stt_state", sa.Text, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("worker_status")
