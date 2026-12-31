# SPDX-License-Identifier: AGPL-3.0-or-later
"""Transfer run history."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import select

from voiceintake.api.deps import SessionDep
from voiceintake.api.errors import ErrorBody, not_found
from voiceintake.api.schemas import TransferItemRow, TransferList, TransferRunDetail, TransferRunRow
from voiceintake.db.models import Recording, TransferItem, TransferRun

router = APIRouter(tags=["transfers"])


def item_rows(session: SessionDep, *conditions: object) -> list[TransferItemRow]:
    stmt = (
        select(TransferItem, Recording.original_name)
        .outerjoin(Recording, Recording.id == TransferItem.recording_id)
        .where(*conditions)  # type: ignore[arg-type]
        .order_by(TransferItem.id)
    )
    out = []
    for item, name in session.execute(stmt).all():
        row = TransferItemRow.model_validate(item)
        row.recording_original_name = name
        out.append(row)
    return out


@router.get("/transfers")
def list_transfers(session: SessionDep, limit: Annotated[int, Query(ge=1, le=500)] = 50) -> TransferList:
    runs = session.scalars(
        select(TransferRun).order_by(TransferRun.started_at.desc(), TransferRun.id.desc()).limit(limit)
    )
    return TransferList(items=[TransferRunRow.model_validate(r) for r in runs])


@router.get("/transfers/{run_id}", responses={404: {"model": ErrorBody}})
def get_transfer(run_id: uuid.UUID, session: SessionDep) -> TransferRunDetail:
    run = session.get(TransferRun, run_id)
    if run is None:
        raise not_found("transfer run")
    base = TransferRunRow.model_validate(run).model_dump()
    return TransferRunDetail(**base, items=item_rows(session, TransferItem.run_id == run_id))
