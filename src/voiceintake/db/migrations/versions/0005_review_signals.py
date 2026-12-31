# SPDX-License-Identifier: AGPL-3.0-or-later
"""Review signals and the classifier input hash (design D7, rows 52-54).

Adds `reviews.method`, `reviews.transcript_issue`, `reviews.note` and `tag_suggestions.input_sha256`. Every column
is either nullable or has a server default, so rows written before this revision stay valid (reviews read back
`single`, false, null; suggestions have a null hash).

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("reviews", sa.Column("method", sa.Text, nullable=False, server_default="single"))
    op.create_check_constraint("ck_reviews_method", "reviews", "method IN ('single', 'bulk')")
    op.add_column("reviews", sa.Column("transcript_issue", sa.Boolean, nullable=False, server_default=sa.text("false")))
    op.add_column("reviews", sa.Column("note", sa.Text))
    op.add_column("tag_suggestions", sa.Column("input_sha256", sa.String(64)))


def downgrade() -> None:
    op.drop_column("tag_suggestions", "input_sha256")
    op.drop_column("reviews", "note")
    op.drop_column("reviews", "transcript_issue")
    op.drop_constraint("ck_reviews_method", "reviews", type_="check")
    op.drop_column("reviews", "method")
