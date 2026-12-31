# SPDX-License-Identifier: AGPL-3.0-or-later
"""Categories: list, create, versioned edit and history, plus the classifier version history (design D7, D14).

Rules (reserved and duplicate names, versions, flagging) live in `voiceintake.tagging.categories`; its `CategoryError`
becomes a 404, 409 or 422 error body in `api.errors`. This module only owns the transaction.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from voiceintake.api.deps import SessionDep, SettingsDep
from voiceintake.api.errors import ErrorBody
from voiceintake.api.schemas import (
    CategoryCreate,
    CategoryEditResult,
    CategoryList,
    CategoryPatch,
    CategoryRow,
    CategoryVersionList,
    CategoryVersionRow,
    ClassifierVersionList,
    ClassifierVersionRow,
)
from voiceintake.db.enums import CategoryOrigin
from voiceintake.db.models import Category, ClassifierVersion, TagSuggestion
from voiceintake.tagging.categories import (
    create_category,
    edit_category,
    flagged_condition,
    get_category,
    get_versions,
    usage_count,
    usage_counts,
)

router = APIRouter(tags=["categories"])

_CATEGORY_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorBody},
    409: {"model": ErrorBody},
    422: {"model": ErrorBody},
}


def _row(category: Category, usage_count: int, flagged_count: int) -> CategoryRow:
    return CategoryRow(
        id=category.id,
        name=category.name,
        kind=category.kind,
        description=category.description,
        origin=category.origin,
        active=category.active,
        version=category.version,
        created_at=category.created_at,
        updated_at=category.updated_at,
        usage_count=usage_count,
        flagged_count=flagged_count,
    )


@router.get("/categories")
def list_categories(session: SessionDep) -> CategoryList:
    """Every category, active or not, by name, with its assigned recordings and flagged pending suggestions."""
    usage = usage_counts(session)
    flagged = dict(
        session.execute(
            select(TagSuggestion.best_category_id, func.count())
            .where(flagged_condition())
            .group_by(TagSuggestion.best_category_id)
        ).all()
    )
    categories = session.scalars(select(Category).order_by(func.lower(Category.name), Category.id))
    return CategoryList(items=[_row(c, usage.get(c.id, 0), flagged.get(c.id, 0)) for c in categories])


@router.post("/categories", status_code=201, responses={422: {"model": ErrorBody}})
def create_human_category(body: CategoryCreate, session: SessionDep, settings: SettingsDep) -> CategoryRow:
    """A category of origin `human` at version 1. Reserved and duplicate names are 422 on field `name`."""
    category = create_category(
        session,
        name=body.name,
        kind=body.kind.value,
        description=body.description,
        origin=CategoryOrigin.human,
        edited_by=settings.REVIEWER_NAME,
        change_note=body.change_note,
    )
    session.commit()
    return _row(category, 0, 0)


@router.patch("/categories/{category_id}", responses=_CATEGORY_ERRORS)
def patch_category(
    category_id: uuid.UUID, body: CategoryPatch, session: SessionDep, settings: SettingsDep
) -> CategoryEditResult:
    """Edit under `expected_version` (409 `stale_version` on a mismatch). A save that changes nothing is a 200."""
    edit = edit_category(
        session,
        category_id,
        expected_version=body.expected_version,
        edited_by=settings.REVIEWER_NAME,
        name=body.name,
        description=body.description,
        kind=body.kind.value if body.kind is not None else None,
        active=body.active,
        change_note=body.change_note,
    )
    session.commit()
    return CategoryEditResult(
        category=_row(edit.category, usage_count(session, category_id), edit.flagged),
        changed=edit.changed,
        flagged=edit.flagged,
    )


@router.get("/categories/{category_id}/versions", responses={404: {"model": ErrorBody}})
def list_category_versions(category_id: uuid.UUID, session: SessionDep) -> CategoryVersionList:
    get_category(session, category_id)  # 404 for an unknown category
    return CategoryVersionList(items=[CategoryVersionRow.model_validate(v) for v in get_versions(session, category_id)])


@router.get("/classifier-versions")
def list_classifier_versions(
    session: SessionDep, limit: Annotated[int, Query(ge=1, le=500)] = 50
) -> ClassifierVersionList:
    stmt = (
        select(ClassifierVersion)
        .order_by(ClassifierVersion.created_at.desc(), ClassifierVersion.id.desc())
        .limit(limit)
    )
    return ClassifierVersionList(items=[ClassifierVersionRow.model_validate(v) for v in session.scalars(stmt)])
