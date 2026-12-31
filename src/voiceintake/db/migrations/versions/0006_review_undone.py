# SPDX-License-Identifier: AGPL-3.0-or-later
"""Un-discard marks the discard review as undone (design D7, row 59, task 9.6).

Adds the nullable `reviews.undone_at`. Un-discard sets it on the recording's discard reviews, so none of them
reads as the standing decision any more.

Backfill: every discard review that was un-discarded before this revision gets `undone_at = now()` (the migration's
own time; the real time of the un-discard was never stored, and the migration time is later than the review, so the
timeline order stays right). That is every discard review of a recording that is not discarded now, and, on a
recording discarded now, every discard review older than `discarded_at`: the first discard of a cycle sets
`discarded_at` to its own `reviewed_at` and later discards keep it, so an older one belongs to a cycle that was undone.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

_BACKFILL = """
UPDATE reviews SET undone_at = now()
FROM tag_suggestions s
JOIN transcripts t ON t.id = s.transcript_id
JOIN recordings rec ON rec.id = t.recording_id
WHERE s.id = reviews.suggestion_id AND reviews.action = 'discard' AND reviews.undone_at IS NULL
  AND (rec.discarded_at IS NULL OR reviews.reviewed_at < rec.discarded_at)
"""


def upgrade() -> None:
    op.add_column("reviews", sa.Column("undone_at", sa.DateTime(timezone=True)))
    op.execute(_BACKFILL)


def downgrade() -> None:
    op.drop_column("reviews", "undone_at")
