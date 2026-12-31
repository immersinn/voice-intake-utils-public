# SPDX-License-Identifier: AGPL-3.0-or-later
"""Seed categories (design D7, round-2 Q5)."""

from dataclasses import dataclass

from sqlalchemy import Connection, text


@dataclass(frozen=True)
class SeedCategory:
    name: str
    kind: str
    description: str


SEED_CATEGORIES: tuple[SeedCategory, ...] = (
    SeedCategory(
        "Journal",
        "journal",
        "Personal diary or journal reflections: how my day went, feelings, personal thoughts not aimed at "
        "producing an artifact.",
    ),
    SeedCategory(
        "Article",
        "article",
        "Ideas, outlines or drafts for a written piece (blog post or article) on a topic, e.g. agent harnesses.",
    ),
    SeedCategory(
        "VoiceIntake",
        "project",
        "Requirements, feature ideas, specs or plans for the VoiceIntake project itself.",
    ),
)

_INSERT_CATEGORY = text(
    "INSERT INTO categories (name, kind, description, origin, active, version) "
    "VALUES (:name, :kind, :description, 'seed', true, 1) "
    "ON CONFLICT (lower(name)) DO NOTHING RETURNING id"
)
_INSERT_VERSION = text(
    "INSERT INTO category_versions (category_id, version, name, kind, description, active, edited_by) "
    "VALUES (:id, 1, :name, :kind, :description, true, 'seed') ON CONFLICT (category_id, version) DO NOTHING"
)


def seed_categories(connection: Connection) -> None:
    """Insert the seed categories (version 1) and their history rows. Idempotent."""
    for cat in SEED_CATEGORIES:
        params = {"name": cat.name, "kind": cat.kind, "description": cat.description}
        new_id = connection.execute(_INSERT_CATEGORY, params).scalar()
        if new_id is not None:
            connection.execute(_INSERT_VERSION, {**params, "id": new_id})
