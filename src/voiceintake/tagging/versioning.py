# SPDX-License-Identifier: AGPL-3.0-or-later
"""Classifier versions (design D5): the fingerprint, and the one place tagging touches the database.

`fingerprint` is pure and used by the graph. `get_or_create_classifier_version` is called by the worker, never from
inside the graph.
"""

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from voiceintake.db.models import ClassifierVersion
from voiceintake.tagging.schema import CategoryOption


def fingerprint(
    provider: str,
    model: str,
    prompt_template: str,
    n_chars: int,
    schema_version: int,
    categories: Sequence[CategoryOption],
) -> str:
    """sha256 over provider, model, the prompt template's sha256, `n_chars`, the schema version and the sorted
    `(category_id, category_version)` pairs. Names and descriptions are not hashed: editing one bumps the version."""
    parts = [
        provider,
        model,
        hashlib.sha256(prompt_template.encode("utf-8")).hexdigest(),
        n_chars,
        schema_version,
        sorted((str(category.id), category.version) for category in categories),
    ]
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode("utf-8")).hexdigest()


def get_or_create_classifier_version(
    session: Session,
    *,
    provider: str,
    model: str,
    prompt_template: str,
    n_chars: int,
    schema_version: int,
    category_snapshot: list[dict[str, Any]],
    fingerprint: str,
) -> ClassifierVersion:
    """The `classifier_versions` row for `fingerprint`, inserted with its snapshot if it does not exist yet.

    Race-safe: `INSERT … ON CONFLICT (fingerprint) DO NOTHING`, then a select. A concurrent insert makes the
    statement wait for the other transaction; the select after it sees the committed row. An existing row is never
    changed. The caller owns the transaction (this flushes, it does not commit).
    """
    session.execute(
        insert(ClassifierVersion)
        .values(
            fingerprint=fingerprint,
            provider=provider,
            model=model,
            prompt_template=prompt_template,
            n_chars=n_chars,
            schema_version=schema_version,
            category_snapshot=category_snapshot,
        )
        .on_conflict_do_nothing(index_elements=[ClassifierVersion.fingerprint])
    )
    return session.execute(select(ClassifierVersion).where(ClassifierVersion.fingerprint == fingerprint)).scalar_one()
