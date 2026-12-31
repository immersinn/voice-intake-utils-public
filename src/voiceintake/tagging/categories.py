# SPDX-License-Identifier: AGPL-3.0-or-later
"""Category service (design D7 "Category edits", D14, D18): create, versioned edits, flagging and usage counts.

The service never commits: the caller (an API route, the review decision, a test) owns the transaction, so a category
and its history row, or an edit and the review that triggered it, land together or not at all.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, and_, exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from voiceintake.db.enums import CategoryKind, CategoryOrigin, ErrorCode, SuggestionStatus
from voiceintake.db.models import RESERVED_NAMES, Category, CategoryVersion, Recording, TagSuggestion

NAME_MAX_LENGTH = 60
NAME_INDEX = "uq_categories_lower_name"


class CategoryError(Exception):
    """A rejected category change. `code` is a D18 error code, `field` the offending request field (or None)."""

    def __init__(self, code: str, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = message
        self.field = field


@dataclass(frozen=True)
class CategoryEdit:
    """Result of `edit_category`: the category, whether anything changed, and the pending suggestions now flagged."""

    category: Category
    changed: bool
    flagged: int


def validate_name(session: Session, name: str, *, exclude_id: uuid.UUID | None = None) -> str:
    """Return the stripped name, or raise `CategoryError` if it is empty, too long, reserved or a duplicate.

    The duplicate check is case-insensitive across active and inactive categories; `exclude_id` leaves one category
    out of it, so renaming a category to a different letter case of its own name is allowed.
    """
    name = name.strip()
    if not name:
        raise CategoryError(ErrorCode.validation_error, "name must not be empty", "name")
    if len(name) > NAME_MAX_LENGTH:
        raise CategoryError(
            ErrorCode.validation_error, f"name must be at most {NAME_MAX_LENGTH} characters long", "name"
        )
    if name.lower() in RESERVED_NAMES:
        raise CategoryError(ErrorCode.reserved_name, f"{name!r} is a reserved name; pick a specific one", "name")
    clash = select(Category.id).where(func.lower(Category.name) == func.lower(name))
    if exclude_id is not None:
        clash = clash.where(Category.id != exclude_id)
    if session.scalars(clash.limit(1)).first() is not None:
        raise _duplicate(name)
    return name


def _duplicate(name: str) -> CategoryError:
    return CategoryError(ErrorCode.duplicate_name, f"a category named {name!r} already exists", "name")


def _is_name_clash(exc: IntegrityError) -> bool:
    """True if `exc` is a violation of the unique index on the lowercased name (the driver names the index)."""
    return getattr(getattr(exc.orig, "diag", None), "constraint_name", None) == NAME_INDEX


def validate_kind(kind: str) -> str:
    """Return `kind` as its plain string value, or raise `CategoryError` if it is not a `CategoryKind`."""
    try:
        return CategoryKind(kind).value
    except ValueError:
        valid = ", ".join(k.value for k in CategoryKind)
        raise CategoryError(ErrorCode.validation_error, f"kind must be one of: {valid}", "kind") from None


def validate_description(description: str) -> str:
    """Return the stripped description, or raise `CategoryError` if it is empty."""
    description = description.strip()
    if not description:
        raise CategoryError(ErrorCode.validation_error, "description must not be empty", "description")
    return description


def _note(change_note: str | None) -> str | None:
    return (change_note or "").strip() or None


def get_category(session: Session, category_id: uuid.UUID, *, for_update: bool = False) -> Category:
    """Load a category (optionally `SELECT ... FOR UPDATE`, refreshed from the row), or raise `not_found`."""
    stmt = select(Category).where(Category.id == category_id).execution_options(populate_existing=True)
    if for_update:
        stmt = stmt.with_for_update()
    category = session.scalars(stmt).one_or_none()
    if category is None:
        raise CategoryError(ErrorCode.not_found, f"category {category_id} not found")
    return category


def _history_row(
    category: Category, *, edited_by: str, change_note: str | None, edited_at: datetime
) -> CategoryVersion:
    return CategoryVersion(
        category_id=category.id,
        version=category.version,
        name=category.name,
        kind=category.kind,
        description=category.description,
        active=category.active,
        change_note=change_note,
        edited_by=edited_by,
        edited_at=edited_at,
    )


def create_category(
    session: Session,
    *,
    name: str,
    kind: str,
    description: str,
    origin: CategoryOrigin,
    edited_by: str,
    change_note: str | None = None,
) -> Category:
    """Create a category at version 1 with its history row. Flushes, never commits.

    The name check is a SELECT, so two creates of one name that run together both pass it; the unique index decides.
    The insert runs in a savepoint, so the loser gets `duplicate_name` like any other duplicate and the caller's
    transaction (and the locks it holds) stays usable.
    """
    name = validate_name(session, name)
    kind = validate_kind(kind)
    description = validate_description(description)
    now = datetime.now(UTC)
    category = Category(
        name=name,
        kind=kind,
        description=description,
        origin=origin.value,
        active=True,
        version=1,
        created_at=now,
        updated_at=now,
    )
    try:
        with session.begin_nested():
            session.add(category)
            session.flush()
    except IntegrityError as exc:
        if not _is_name_clash(exc):
            raise
        raise _duplicate(name) from None
    session.add(_history_row(category, edited_by=edited_by, change_note=_note(change_note), edited_at=now))
    session.flush()
    return category


def edit_category(
    session: Session,
    category_id: uuid.UUID,
    *,
    expected_version: int,
    edited_by: str,
    name: str | None = None,
    description: str | None = None,
    kind: str | None = None,
    active: bool | None = None,
    change_note: str | None = None,
) -> CategoryEdit:
    """Apply an edit under a row lock. Raises `not_found` or `stale_version` before looking at the fields.

    Fields left as None are not touched. A save that changes nothing (after stripping) returns `changed=False` without
    a version bump or history row; otherwise the version goes up by exactly 1 and a history row holds the full new
    definition. Activating and deactivating (`active=`) are versioned the same way. Flushes, never commits.
    """
    category = get_category(session, category_id, for_update=True)
    if expected_version != category.version:
        raise CategoryError(
            ErrorCode.stale_version,
            f"category is at version {category.version}, not {expected_version}; reload and retry",
            "expected_version",
        )

    changes: dict[str, object] = {}
    if name is not None and name.strip() != category.name:
        changes["name"] = validate_name(session, name, exclude_id=category.id)
    if description is not None and description.strip() != category.description:
        changes["description"] = validate_description(description)
    if kind is not None and kind != category.kind:
        changes["kind"] = validate_kind(kind)
    if active is not None and active != category.active:
        changes["active"] = active
    if not changes:
        return CategoryEdit(category, changed=False, flagged=count_flagged(session, category.id))

    now = datetime.now(UTC)
    try:
        with session.begin_nested():  # a rename racing another one of the same name loses to the unique index
            for field, value in changes.items():
                setattr(category, field, value)
            category.version += 1
            category.updated_at = now
            session.add(_history_row(category, edited_by=edited_by, change_note=_note(change_note), edited_at=now))
            session.flush()
    except IntegrityError as exc:
        if not _is_name_clash(exc):
            raise
        raise _duplicate(str(changes["name"])) from None
    return CategoryEdit(category, changed=True, flagged=count_flagged(session, category.id))


def active_categories(session: Session) -> list[Category]:
    """Active categories ordered by lowercased name, then id: what the classifier is offered."""
    stmt = select(Category).where(Category.active.is_(True)).order_by(func.lower(Category.name), Category.id)
    return list(session.scalars(stmt))


def category_names(session: Session) -> set[str]:
    """Every category name, lowercased, active and inactive: the classifier validator's duplicate check."""
    return {name.lower() for name in session.scalars(select(Category.name))}


def flagged_condition() -> ColumnElement[bool]:
    """SQL condition on `TagSuggestion`: pending, and its category was edited after the suggestion was made.

    Self-contained (a correlated EXISTS over an aliased category), so it works in any query that selects from
    `tag_suggestions`, with or without a join to `categories`.
    """
    current = aliased(Category)
    edited_since = (
        exists()
        .where(current.id == TagSuggestion.best_category_id, current.version > TagSuggestion.best_category_version)
        .correlate(TagSuggestion)
    )
    return and_(
        TagSuggestion.status == SuggestionStatus.pending.value,
        TagSuggestion.best_category_id.is_not(None),
        edited_since,
    )


def count_flagged(session: Session, category_id: uuid.UUID | None = None) -> int:
    """Pending suggestions flagged "category edited", for one category or (with None) for all of them."""
    stmt = select(func.count()).select_from(TagSuggestion).where(flagged_condition())
    if category_id is not None:
        stmt = stmt.where(TagSuggestion.best_category_id == category_id)
    return session.scalar(stmt) or 0


def usage_counts(session: Session) -> dict[uuid.UUID, int]:
    """Recordings currently assigned to each category. Categories with none are absent: use `.get(id, 0)`."""
    stmt = (
        select(Recording.category_id, func.count())
        .where(Recording.category_id.is_not(None))
        .group_by(Recording.category_id)
    )
    return {category_id: count for category_id, count in session.execute(stmt) if category_id is not None}


def usage_count(session: Session, category_id: uuid.UUID) -> int:
    """Recordings currently assigned to one category (what `usage_counts` reports for it, without the GROUP BY)."""
    stmt = select(func.count()).select_from(Recording).where(Recording.category_id == category_id)
    return session.scalar(stmt) or 0


def get_versions(session: Session, category_id: uuid.UUID) -> list[CategoryVersion]:
    """A category's full history, oldest version first."""
    stmt = select(CategoryVersion).where(CategoryVersion.category_id == category_id).order_by(CategoryVersion.version)
    return list(session.scalars(stmt))
