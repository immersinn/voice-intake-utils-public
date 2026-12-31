# SPDX-License-Identifier: AGPL-3.0-or-later
"""Seed the three starting categories with their version-1 history rows.

Revision ID: 0002
Revises: 0001
"""

from alembic import op
from sqlalchemy import text

from voiceintake.db.seed import SEED_CATEGORIES, seed_categories

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    seed_categories(op.get_bind())


def downgrade() -> None:
    bind = op.get_bind()
    names = [c.name.lower() for c in SEED_CATEGORIES]
    bind.execute(
        text(
            "DELETE FROM category_versions WHERE category_id IN (SELECT id FROM categories WHERE lower(name) = ANY(:n))"
        ),
        {"n": names},
    )
    bind.execute(text("DELETE FROM categories WHERE lower(name) = ANY(:n)"), {"n": names})
