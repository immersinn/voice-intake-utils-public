# SPDX-License-Identifier: AGPL-3.0-or-later
import threading
import uuid
from dataclasses import replace
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from voiceintake.db.models import ClassifierVersion
from voiceintake.tagging.prompt import PROMPT_TEMPLATE, assign_keys, category_snapshot
from voiceintake.tagging.schema import SCHEMA_VERSION, CategoryOption
from voiceintake.tagging.versioning import fingerprint, get_or_create_classifier_version

CATEGORIES = [
    CategoryOption(uuid.UUID(int=1), 1, "Journal", "journal", "Daily notes."),
    CategoryOption(uuid.UUID(int=2), 3, "Article", "article", "Writing."),
]
BASE: dict[str, Any] = {
    "provider": "anthropic",
    "model": "claude-haiku-5-5",
    "prompt_template": PROMPT_TEMPLATE,
    "n_chars": 2000,
    "schema_version": SCHEMA_VERSION,
    "categories": CATEGORIES,
}


def fp(**over: Any) -> str:
    return fingerprint(**{**BASE, **over})


def test_fingerprint_is_a_stable_sha256() -> None:
    assert fp() == fp()
    assert len(fp()) == 64
    int(fp(), 16)


@pytest.mark.parametrize(
    "change",
    [
        {"provider": "openai"},
        {"model": "claude-sonnet-5-5"},
        {"prompt_template": PROMPT_TEMPLATE + "\n"},
        {"n_chars": 1000},
        {"schema_version": SCHEMA_VERSION + 1},
        {"categories": CATEGORIES[:1]},  # category deactivated
        {"categories": [*CATEGORIES, CategoryOption(uuid.UUID(int=3), 1, "New", "project", "d")]},  # category added
        {"categories": [CATEGORIES[0], replace(CATEGORIES[1], version=4)]},  # category edited
        {"categories": [CATEGORIES[0], replace(CATEGORIES[1], id=uuid.UUID(int=9))]},  # different category
    ],
    ids=["provider", "model", "template", "n_chars", "schema", "deactivated", "added", "edited", "other_id"],
)
def test_each_input_changes_the_fingerprint(change: dict[str, Any]) -> None:
    assert fp(**change) != fp()


def test_fingerprint_does_not_depend_on_category_order_or_text() -> None:
    assert fp(categories=list(reversed(CATEGORIES))) == fp()
    # names and descriptions are covered by the version number, not hashed
    assert fp(categories=[replace(c, description="changed") for c in CATEGORIES]) == fp()


def snapshot() -> list[dict[str, Any]]:
    return category_snapshot(assign_keys(CATEGORIES))


def create(session: Session, **over: Any) -> ClassifierVersion:
    values: dict[str, Any] = {
        "provider": "anthropic",
        "model": "claude-haiku-5-5",
        "prompt_template": PROMPT_TEMPLATE,
        "n_chars": 2000,
        "schema_version": SCHEMA_VERSION,
        "category_snapshot": snapshot(),
        "fingerprint": fp(),
    }
    return get_or_create_classifier_version(session, **{**values, **over})


def test_creates_a_row_with_its_snapshot(session: Session) -> None:
    row = create(session)
    session.commit()
    assert row.id is not None
    assert row.fingerprint == fp()
    assert row.provider == "anthropic"
    assert row.model == "claude-haiku-5-5"
    assert row.prompt_template == PROMPT_TEMPLATE
    assert row.n_chars == 2000
    assert row.schema_version == SCHEMA_VERSION
    assert row.category_snapshot == snapshot()
    assert row.created_at is not None


def test_get_or_create_is_idempotent_and_never_mutates(session: Session) -> None:
    first = create(session)
    session.commit()
    again = create(session, category_snapshot=[{"key": "C1", "tampered": True}], n_chars=5, model="other")
    session.commit()
    assert again.id == first.id
    assert session.scalar(select(func.count()).select_from(ClassifierVersion)) == 1
    session.refresh(again)
    assert again.category_snapshot == snapshot()
    assert again.n_chars == 2000
    assert again.model == "claude-haiku-5-5"


def test_a_new_fingerprint_makes_a_new_row(session: Session) -> None:
    first = create(session)
    second = create(session, fingerprint=fp(n_chars=1000), n_chars=1000)
    session.commit()
    assert first.id != second.id
    assert session.scalar(select(func.count()).select_from(ClassifierVersion)) == 2


def test_concurrent_creation_yields_one_row(session: Session) -> None:
    engine = session.get_bind()
    first = create(session)  # inserted, not committed: the other transaction must wait on the unique index
    ids: list[uuid.UUID] = []

    def other() -> None:
        with Session(engine) as second_session:
            ids.append(create(second_session).id)
            second_session.commit()

    thread = threading.Thread(target=other)
    thread.start()
    thread.join(timeout=0.5)
    assert thread.is_alive(), "the second insert should be waiting for the first transaction"
    session.commit()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert ids == [first.id]
    assert session.scalar(select(func.count()).select_from(ClassifierVersion)) == 1
