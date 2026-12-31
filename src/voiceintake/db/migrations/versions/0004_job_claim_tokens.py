# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fence job claims with a generation token.

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("claim_token", sa.Uuid))


def downgrade() -> None:
    op.drop_column("jobs", "claim_token")
