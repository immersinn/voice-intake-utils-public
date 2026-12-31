# SPDX-License-Identifier: AGPL-3.0-or-later
"""Why a transcript was superseded (adopt-fluid-speech-pro, design D3, task 3.1).

Adds the nullable `transcripts.supersede_reason`, fills it for the rows already `superseded` (the backfill's imported
faster-whisper `small.en` transcripts, the only way a row became `superseded` before this revision) with the text the
backfill writes for new imports, then adds `ck_transcripts_supersede_reason`: a reason if and only if the row is
`superseded`. The text is written by code and never holds transcript text. The downgrade drops the CHECK and the column.

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

# Equal to voiceintake.transfer.backfill's reason; a test holds the two together (a migration never imports app code).
BACKFILL_REASON = "imported by backfill: faster-whisper small.en"
CHECK = "ck_transcripts_supersede_reason"


def upgrade() -> None:
    op.add_column("transcripts", sa.Column("supersede_reason", sa.Text))
    op.execute(
        sa.text("UPDATE transcripts SET supersede_reason = :reason WHERE status = 'superseded'").bindparams(
            reason=BACKFILL_REASON
        )
    )
    op.create_check_constraint(CHECK, "transcripts", "(status = 'superseded') = (supersede_reason IS NOT NULL)")


def downgrade() -> None:
    op.drop_constraint(CHECK, "transcripts", type_="check")
    op.drop_column("transcripts", "supersede_reason")
