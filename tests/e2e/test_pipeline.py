# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end script (task 10.1, in-process half): fake recorder, fake STT engine, scripted LLM, real database and API.

One flow: transfer, transcribe, tag, then review through the API (accept, change, accept-new, discard), the status
counts, a category edit that flags a pending item, a re-tag that supersedes it, and an un-discard that re-queues a
re-tag. Telemetry goes to the process's JSONL file, which the test reads back for metric names and span attributes.
"""

import csv
import json
from pathlib import Path
from typing import Any

import pytest
from db_helpers import seed_category
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from tagging.fake_llm import classification
from worker.tag_helpers import category_key, make_classifier

from voiceintake import telemetry
from voiceintake.api.app import create_app
from voiceintake.config import Settings
from voiceintake.db.enums import Trigger
from voiceintake.db.models import Job, Recording, TagSuggestion, Transcript, TransferRun
from voiceintake.db.session import get_session_factory
from voiceintake.stt.fake import FakeEngine
from voiceintake.transfer.device import DeviceInfo
from voiceintake.transfer.manifest import MANIFEST_COLUMNS, MANIFEST_NAME
from voiceintake.transfer.run import run_transfer
from voiceintake.worker.tag import process_one_tag
from voiceintake.worker.transcribe import process_one

FILES = {
    "REC_FILE/FOLDER01/261109_1647.mp3": b"audio-one",
    "REC_FILE/FOLDER01/261109_1650.mp3": b"audio-two",
    "REC_FILE/FOLDER02/261110_0900.mp3": b"audio-three",
    "REC_FILE/FOLDER02/261110_0915.wav": b"audio-four",
    "REC_FILE/FOLDER03/261111_1200.mp3": b"audio-five",
}
NOT_TRANSFERRED = {"MUSIC/song.mp3": b"music", "REC_FILE/RADIO01/r.mp3": b"radio"}
PROPOSAL = {"name": "Home Renovation", "kind": "project", "description": "Work on the house.", "rationale": "No fit."}
TRANSCRIPT_TEXT = "hello world"  # the FakeEngine's default segment; must never reach a span or a metric
METRICS_EMITTED = {
    "vi.transfer.files",
    "vi.stt.rtf",
    "vi.stt.audio_seconds",
    "vi.tagging.latency_ms",
    "vi.tagging.tokens",
    "vi.review.decisions",
}
METRIC_ATTRIBUTES = {
    "vi.transfer.files": {"outcome"},
    "vi.stt.rtf": {"stt.model"},
    "vi.stt.audio_seconds": {"stt.model"},
    "vi.tagging.latency_ms": {"llm.model"},
    "vi.tagging.tokens": {"direction", "llm.model"},
    "vi.review.decisions": {"action", "bucket", "method", "transcript_issue"},
}


def drain_transcribe(factory: sessionmaker[Session], settings: Settings) -> int:
    engine, n = FakeEngine(duration_s=3.0), 0
    while process_one(factory, engine, settings, transcripts_dir=Path(settings.TRANSCRIPTS_DIR)):
        n += 1
    return n


def drain_tag(factory: sessionmaker[Session], settings: Settings, script: list[Any]) -> int:
    classifier, llm = make_classifier(script)
    n = 0
    while process_one_tag(factory, classifier, settings, transcripts_dir=Path(settings.TRANSCRIPTS_DIR)):
        n += 1
    assert len(llm.calls) == len(script)
    return n


def decide(client: TestClient, item: dict[str, Any], action: str, **body: Any) -> dict[str, Any]:
    response = client.post(
        f"/api/review/items/{item['id']}/decision",
        json={"action": action, "expected_status": "pending", **body},
    )
    assert response.status_code == 200, response.text
    return response.json()


def stages(client: TestClient) -> dict[str, int]:
    response = client.get("/api/stats")
    assert response.status_code == 200
    return response.json()["pipeline_stages"]


def jsonl_rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_pipeline_end_to_end(settings: Settings, session: Session, migrated_engine: object, tmp_path: Path) -> None:
    tag_settings = settings.model_copy(update={"ANTHROPIC_API_KEY": SecretStr("test-key")})
    factory = get_session_factory(settings.database_url)
    telemetry.reset_telemetry_for_tests()
    telemetry.init_telemetry(telemetry.SERVICE_CLI, settings)
    otel_path = telemetry.jsonl_path()
    assert otel_path is not None

    # ---- a recorder in the layout of the real one, with folders and files the transfer must leave alone
    root = tmp_path / "mnt" / "IC RECORDER"
    for rel, data in {**FILES, **NOT_TRANSFERRED}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    device = DeviceInfo(root=root, label="IC RECORDER", device_id="E2EDEV")

    # ---- transfer
    run = run_transfer(device, trigger=Trigger.cli, settings=settings, session_factory=factory)
    assert run is not None and run.status == "succeeded"
    assert (run.discovered, run.copied, run.failed) == (len(FILES), len(FILES), 0)
    assert run.trace_id
    for rel in NOT_TRANSFERRED:
        assert (root / rel).exists()
    with factory() as s:
        recordings = list(s.scalars(select(Recording).order_by(Recording.id)))
        assert sorted(r.original_name for r in recordings) == sorted(Path(rel).name for rel in FILES)
        assert all(r.trace_id and r.status in ("verified", "archived") for r in recordings)
        assert all(Path(r.raw_path).exists() for r in recordings)
        assert s.scalars(select(TransferRun)).one().trace_id == run.trace_id
        by_id = {str(r.id): r for r in recordings}
    manifest = Path(settings.RAW_DATA_DIR) / MANIFEST_NAME
    with manifest.open(newline="") as fh:
        manifest_rows = list(csv.DictReader(fh))
    assert tuple(manifest_rows[0]) == MANIFEST_COLUMNS
    assert {row["recording_id"]: row["original_name"] for row in manifest_rows} == {
        rid: r.original_name for rid, r in by_id.items()
    }

    # ---- transcribe (fake engine), then tag (scripted model); the tag jobs were queued by the transcribe jobs
    assert drain_transcribe(factory, settings) == len(FILES)
    with factory() as s:
        transcripts = list(s.scalars(select(Transcript)))
        assert len(transcripts) == len(FILES) and all(t.status == "done" and t.trace_id for t in transcripts)
        assert all(Path(t.md_path or "").exists() and Path(t.json_path or "").exists() for t in transcripts)
        assert all(j.trace_id for j in s.scalars(select(Job).where(Job.kind == "transcribe")))
    journal, article = category_key(session, "Journal"), category_key(session, "Article")
    voice = category_key(session, "VoiceIntake")
    script = [
        classification(journal, 0.91),  # accepted
        classification(journal, 0.9, alternatives=[(article, 0.5)]),  # changed to Article
        classification(voice, 0.55, new_category=PROPOSAL),  # accept-new
        classification(article, 0.9),  # discarded, un-discarded later
        classification(voice, 0.92),  # left pending: category edit flags it, re-tag supersedes it
    ]
    assert drain_tag(factory, tag_settings, script) == len(FILES)
    with factory() as s:
        suggestions = list(s.scalars(select(TagSuggestion).order_by(TagSuggestion.id)))
        assert [x.status for x in suggestions] == ["pending"] * len(FILES)
        assert all(x.trace_id for x in suggestions)
        assert [x.bucket for x in suggestions] == ["high", "high", "new", "high", "high"]
        assert all(j.status == "done" for j in s.scalars(select(Job)))
        rec_of = {
            x.id: s.get_one(Transcript, x.transcript_id).recording_id for x in suggestions
        }  # suggestion id -> recording id
        ids = [x.id for x in suggestions]

    # ---- review through the API
    with TestClient(create_app(settings)) as client:
        assert stages(client)["reviewed"] == 0
        queue = client.get("/api/review/items").json()
        assert queue["total"] == len(FILES)
        item = {i["id"]: i for i in queue["items"]}
        accept_item, change_item, new_item, discard_item, edit_item = (item[str(i)] for i in ids)
        assert new_item["proposed_category"]["name"] == PROPOSAL["name"]

        accepted = decide(client, accept_item, "accept", note="  good  ")
        assert accepted["final_category"]["name"] == "Journal" and accepted["assignment"] is not None
        with factory() as s:
            article_id = str(seed_category(s, "Article").id)
        changed = decide(client, change_item, "change", category_id=article_id, transcript_issue=True)
        assert changed["final_category"]["name"] == "Article"
        created = decide(client, new_item, "accept_new", new_category={"name": "Renovation"})
        assert created["final_category"]["name"] == "Renovation" and created["final_category"]["origin"] == "suggested"
        discarded = decide(client, discard_item, "discard")
        assert discarded["final_category"] is None and discarded["discarded_at"]
        # a decision made twice, or on a stale status, is refused
        again = client.post(
            f"/api/review/items/{accept_item['id']}/decision", json={"action": "accept", "expected_status": "pending"}
        )
        assert again.status_code == 409

        counts = stages(client)
        assert (counts["reviewed"], counts["discarded"]) == (3, 1)
        assert client.get("/api/review/items").json()["total"] == 1
        categories = {c["name"]: c for c in client.get("/api/categories").json()["items"]}
        assert {"Journal", "Article", "Renovation"} <= set(categories)
        assert (categories["Journal"]["usage_count"], categories["Article"]["usage_count"]) == (1, 1)

        # ---- a category edit flags the pending item whose category it changed
        assert client.get("/api/review/summary").json()["flagged"]["high"] == 0
        voice_row = categories["VoiceIntake"]
        edit = client.patch(
            f"/api/categories/{voice_row['id']}",
            json={"expected_version": voice_row["version"], "description": "Edited description of the project."},
        )
        assert edit.status_code == 200 and edit.json()["flagged"] == 1
        flagged = client.get(f"/api/review/items/{edit_item['id']}").json()
        assert flagged["category_edited"] is True
        assert client.get("/api/review/summary").json()["flagged"]["high"] == 1

        # ---- re-tag: queues a job; the worker's new suggestion supersedes the old one
        retag = client.post(f"/api/review/items/{edit_item['id']}/retag")
        assert retag.status_code == 200 and retag.json()["queued"] == 1
        drain_tag(factory, tag_settings, [classification(journal, 0.88)])
        with factory() as s:
            old = s.get_one(TagSuggestion, ids[4])
            assert old.status == "superseded"
            fresh = s.scalars(
                select(TagSuggestion).where(
                    TagSuggestion.transcript_id == old.transcript_id, TagSuggestion.status == "pending"
                )
            ).one()
            assert fresh.id != old.id and fresh.trace_id
        assert client.get("/api/review/summary").json()["flagged"]["high"] == 0

        # ---- un-discard queues a re-tag of the discarded recording's transcript
        undone = client.post(f"/api/recordings/{rec_of[ids[3]]}/undiscard")
        assert undone.status_code == 200
        with factory() as s:
            queued = list(s.scalars(select(Job).where(Job.kind == "tag", Job.status == "queued")))
            assert [j.recording_id for j in queued] == [rec_of[ids[3]]]
        drain_tag(factory, tag_settings, [classification(article, 0.9)])
        counts = stages(client)
        assert (counts["reviewed"], counts["discarded"]) == (3, 0)
        assert client.get("/api/review/items").json()["total"] == 2
        assert client.get("/api/health").status_code == 200

    telemetry.shutdown_telemetry()
    telemetry.reset_telemetry_for_tests()

    # ---- telemetry: metric names and attribute keys, trace ids, and no text
    rows = jsonl_rows(otel_path)
    metrics = [r for r in rows if r["kind"] == "metric"]
    assert {r["name"] for r in metrics} >= METRICS_EMITTED
    for r in metrics:
        if r["name"] in METRIC_ATTRIBUTES:
            assert set(r["attributes"]) == METRIC_ATTRIBUTES[r["name"]], r["name"]
    spans = [r for r in rows if r["kind"] == "span"]
    names = {s["name"] for s in spans}
    assert {"transfer.run", "transcribe.job", "tag.job"} <= names
    for s in spans:
        for value in s["attributes"].values():
            assert TRANSCRIPT_TEXT not in str(value)
    exported = otel_path.read_text()
    assert "Edited description" not in exported and "Home Renovation" not in exported
    assert "good" not in {str(v) for s in spans for v in s["attributes"].values()}


@pytest.fixture(autouse=True)
def _telemetry_clean() -> Any:  # pyright: ignore[reportUnusedFunction]
    telemetry.reset_telemetry_for_tests()
    yield
    telemetry.reset_telemetry_for_tests()
