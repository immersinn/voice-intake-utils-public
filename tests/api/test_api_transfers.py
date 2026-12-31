# SPDX-License-Identifier: AGPL-3.0-or-later
"""Transfer history endpoints."""

from datetime import UTC, datetime, timedelta

from db_helpers import make_recording
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from voiceintake.db.models import TransferItem, TransferRun


def _run(session: Session, started: datetime, status: str = "succeeded", **kw: object) -> TransferRun:
    run = TransferRun(
        device_label="IC RECORDER", device_id="d1", trigger="cli", status=status, started_at=started, **kw
    )
    session.add(run)
    session.flush()
    return run


def test_list_newest_first_with_limit(client: TestClient, session: Session) -> None:
    now = datetime.now(UTC)
    old = _run(session, now - timedelta(hours=2))
    new = _run(session, now, status="partial", archive_failed=1)
    session.commit()
    body = client.get("/api/transfers").json()
    assert [r["id"] for r in body["items"]] == [str(new.id), str(old.id)]
    assert body["items"][0]["archive_failed"] == 1
    assert len(client.get("/api/transfers", params={"limit": 1}).json()["items"]) == 1
    assert client.get("/api/transfers", params={"limit": 0}).status_code == 422


def test_detail_with_items_and_links(client: TestClient, session: Session) -> None:
    run = _run(session, datetime.now(UTC), status="partial")
    rec = make_recording(session, original_name="one.mp3")
    session.add_all(
        [
            TransferItem(
                run_id=run.id,
                recording_id=rec.id,
                device_path="REC_FILE/one.mp3",
                copy_outcome="copied",
                archive_outcome="archive_failed",
            ),
            TransferItem(
                run_id=run.id, recording_id=None, device_path="REC_FILE/two.mp3", copy_outcome="failed",
                archive_outcome="not_attempted", error_code="io_error", error_message="read failed",
            ),
        ]
    )  # fmt: skip
    session.commit()
    body = client.get(f"/api/transfers/{run.id}").json()
    assert body["status"] == "partial"
    by_path = {i["device_path"]: i for i in body["items"]}
    assert by_path["REC_FILE/one.mp3"]["recording_id"] == str(rec.id)
    assert by_path["REC_FILE/one.mp3"]["recording_original_name"] == "one.mp3"
    assert by_path["REC_FILE/two.mp3"]["recording_id"] is None
    assert by_path["REC_FILE/two.mp3"]["error_code"] == "io_error"
