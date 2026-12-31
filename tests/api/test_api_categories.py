# SPDX-License-Identifier: AGPL-3.0-or-later
"""Categories and classifier-versions endpoints (spec `note-tagging`: registry, versions, management API, flags)."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from db_helpers import (
    assign,
    make_pending_suggestion,
    make_recording,
    make_review,
    make_suggestion,
    make_transcript,
    seed_category,
)
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from voiceintake.api.app import create_app
from voiceintake.config import Settings
from voiceintake.db.enums import Bucket, SuggestionStatus, TranscriptStatus
from voiceintake.db.models import Category, CategoryVersion, ClassifierVersion, Job, Recording, Transcript

MISSING = "00000000-0000-0000-0000-000000000000"


def _by_name(client: TestClient) -> dict[str, dict[str, Any]]:
    r = client.get("/api/categories")
    assert r.status_code == 200
    return {c["name"]: c for c in r.json()["items"]}


def _patch(client: TestClient, category: Category | str, version: int, **fields: Any) -> Any:
    category_id = category if isinstance(category, str) else str(category.id)
    return client.patch(f"/api/categories/{category_id}", json={"expected_version": version, **fields})


def _history(session: Session, category_id: Any) -> list[CategoryVersion]:
    session.expire_all()
    stmt = select(CategoryVersion).where(CategoryVersion.category_id == category_id).order_by(CategoryVersion.version)
    return list(session.scalars(stmt))


# --- list ----------------------------------------------------------------------------------------------------------


def test_scenario_view_categories(client: TestClient, session: Session) -> None:
    journal = seed_category(session, "Journal")
    suggestion = make_pending_suggestion(session, journal)
    rec = session.get_one(Recording, session.get_one(Transcript, suggestion.transcript_id).recording_id)
    assign(session, rec, suggestion, journal)
    session.commit()

    body = client.get("/api/categories").json()
    assert [c["name"] for c in body["items"]] == ["Article", "Journal", "VoiceIntake"]
    rows = _by_name(client)
    assert {n: (c["kind"], c["origin"], c["active"], c["version"]) for n, c in rows.items()} == {
        "Journal": ("journal", "seed", True, 1),
        "Article": ("article", "seed", True, 1),
        "VoiceIntake": ("project", "seed", True, 1),
    }
    assert all(c["description"] and c["created_at"] and c["updated_at"] for c in rows.values())
    assert {n: c["usage_count"] for n, c in rows.items()} == {"Journal": 1, "Article": 0, "VoiceIntake": 0}
    assert {c["flagged_count"] for c in rows.values()} == {0}


# --- create --------------------------------------------------------------------------------------------------------


def test_create_human_category(client: TestClient, session: Session) -> None:
    r = client.post(
        "/api/categories",
        json={
            "name": "  Home Renovation ",
            "kind": "project",
            "description": " Notes on the house. ",
            "change_note": "x",
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert (body["name"], body["kind"], body["origin"], body["active"], body["version"]) == (
        "Home Renovation",
        "project",
        "human",
        True,
        1,
    )
    assert (body["description"], body["usage_count"], body["flagged_count"]) == ("Notes on the house.", 0, 0)
    (version,) = _history(session, body["id"])
    assert (version.version, version.name, version.edited_by, version.change_note) == (
        1,
        "Home Renovation",
        "local",
        "x",
    )
    assert "Home Renovation" in _by_name(client)


@pytest.mark.parametrize("name", ["Other", "OTHER", "misc", "  General ", "none", "Uncategorised"])
def test_scenario_catch_all_rejected_on_create(client: TestClient, session: Session, name: str) -> None:
    r = client.post("/api/categories", json={"name": name, "kind": "journal", "description": "d"})
    assert r.status_code == 422
    assert (r.json()["code"], r.json()["field"]) == ("reserved_name", "name")
    assert session.scalar(select(func.count()).select_from(Category)) == 3


def test_scenario_duplicate_name_rejected_on_create(client: TestClient, session: Session) -> None:
    r = client.post("/api/categories", json={"name": "journal", "kind": "journal", "description": "d"})
    assert r.status_code == 422
    assert (r.json()["code"], r.json()["field"]) == ("duplicate_name", "name")
    # an inactive category still owns its name
    assert _patch(client, seed_category(session, "Article"), 1, active=False).status_code == 200
    r = client.post("/api/categories", json={"name": "ARTICLE", "kind": "article", "description": "d"})
    assert (r.status_code, r.json()["code"]) == (422, "duplicate_name")


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"name": "  ", "kind": "journal", "description": "d"}, "name"),
        ({"name": "x" * 61, "kind": "journal", "description": "d"}, "name"),
        ({"name": "Ideas", "kind": "journal", "description": "   "}, "description"),
        ({"name": "Ideas", "kind": "essay", "description": "d"}, "kind"),
        ({"kind": "journal", "description": "d"}, "name"),
        ({"name": "Ideas", "kind": "journal", "description": "d", "slug": "ideas"}, "slug"),
    ],
)
def test_create_validation_errors(client: TestClient, payload: dict[str, str], field: str) -> None:
    r = client.post("/api/categories", json=payload)
    assert r.status_code == 422
    assert (r.json()["code"], r.json()["field"]) == ("validation_error", field)


# --- edit ----------------------------------------------------------------------------------------------------------


def test_scenario_rename_keeps_identity(client: TestClient, session: Session) -> None:
    project = seed_category(session, "VoiceIntake")
    suggestion = make_pending_suggestion(session, project)
    rec = make_recording(session)
    reviewed = make_suggestion(
        session, make_transcript(session, rec, TranscriptStatus.done), SuggestionStatus.reviewed, category=project
    )
    review = assign(session, rec, reviewed, project)
    session.commit()

    r = _patch(client, project, 1, name="Voice Intake", change_note="spaced")
    assert r.status_code == 200
    body = r.json()
    assert body["changed"] is True
    assert (body["category"]["id"], body["category"]["name"], body["category"]["version"]) == (
        str(project.id),
        "Voice Intake",
        2,
    )
    assert body["category"]["usage_count"] == 1
    session.expire_all()
    # suggestions, reviews and assignments still point at the same UUID
    assert suggestion.best_category_id == project.id
    assert session.get_one(Recording, rec.id).category_id == project.id
    assert review.final_category_id == project.id
    history = _history(session, project.id)
    assert [(h.version, h.name, h.change_note) for h in history] == [
        (1, "VoiceIntake", None),
        (2, "Voice Intake", "spaced"),
    ]
    assert "Voice Intake" in _by_name(client)


def test_scenario_edit_a_description(client: TestClient, session: Session) -> None:
    article = seed_category(session, "Article")
    original = article.description
    r = _patch(client, article, 1, description="A new description.", kind="project", change_note="  ")
    assert r.status_code == 200
    assert (r.json()["category"]["version"], r.json()["category"]["kind"]) == (2, "project")
    first, second = _history(session, article.id)
    assert (first.version, first.description, first.kind) == (1, original, "article")
    assert (second.version, second.description, second.kind, second.change_note) == (
        2,
        "A new description.",
        "project",
        None,
    )


def test_scenario_save_without_changes(client: TestClient, session: Session) -> None:
    article = seed_category(session, "Article")
    same = {"name": " Article ", "description": article.description, "kind": "article", "active": True}
    for fields in ({}, same):
        r = _patch(client, article, 1, **fields)
        assert r.status_code == 200
        assert (r.json()["changed"], r.json()["category"]["version"]) == (False, 1)
    assert len(_history(session, article.id)) == 1


def test_edit_rejects_reserved_and_duplicate_names(client: TestClient, session: Session) -> None:
    journal = seed_category(session, "Journal")
    for name, code in (("Other", "reserved_name"), ("ARTICLE", "duplicate_name")):
        r = _patch(client, journal, 1, name=name)
        assert (r.status_code, r.json()["code"], r.json()["field"]) == (422, code, "name")
    assert len(_history(session, journal.id)) == 1
    # a new letter case of its own name is not a duplicate
    r = _patch(client, journal, 1, name="JOURNAL")
    assert (r.status_code, r.json()["category"]["name"], r.json()["category"]["version"]) == (200, "JOURNAL", 2)


def test_edit_validation_errors(client: TestClient, session: Session) -> None:
    journal = seed_category(session, "Journal")
    r = _patch(client, journal, 1, description="  ")
    assert (r.status_code, r.json()["code"], r.json()["field"]) == (422, "validation_error", "description")
    r = _patch(client, journal, 1, kind="essay")
    assert (r.status_code, r.json()["field"]) == (422, "kind")
    r = client.patch(f"/api/categories/{journal.id}", json={"name": "Diary"})
    assert (r.status_code, r.json()["code"], r.json()["field"]) == (422, "validation_error", "expected_version")
    assert _patch(client, journal, 0, name="Diary").status_code == 422


def test_scenario_concurrent_edit(client: TestClient, session: Session) -> None:
    journal = seed_category(session, "Journal")
    assert _patch(client, journal, 1, description="two").status_code == 200
    assert _patch(client, journal, 2, description="three").status_code == 200
    r = _patch(client, journal, 2, description="stale")
    assert r.status_code == 409
    assert (r.json()["code"], r.json()["field"]) == ("stale_version", "expected_version")
    assert [h.version for h in _history(session, journal.id)] == [1, 2, 3]
    assert _by_name(client)["Journal"]["description"] == "three"


def test_patch_unknown_category(client: TestClient) -> None:
    r = _patch(client, MISSING, 1, name="x")
    assert (r.status_code, r.json()["code"]) == (404, "not_found")


def test_deactivate_and_reactivate_are_versions(client: TestClient, session: Session) -> None:
    article = seed_category(session, "Article")
    off = _patch(client, article, 1, active=False, change_note="retired")
    assert (off.json()["category"]["active"], off.json()["category"]["version"]) == (False, 2)
    on = _patch(client, article, 2, active=True)
    assert (on.json()["category"]["active"], on.json()["category"]["version"]) == (True, 3)
    assert [(h.version, h.active) for h in _history(session, article.id)] == [(1, True), (2, False), (3, True)]


def test_edits_are_recorded_under_the_reviewer_name(
    settings: Settings, migrated_engine: object, session: Session
) -> None:
    named = settings.model_copy(update={"REVIEWER_NAME": "alice"})
    with TestClient(create_app(named)) as client:
        article = seed_category(session, "Article")
        assert _patch(client, article, 1, description="by alice").status_code == 200
        created = client.post("/api/categories", json={"name": "Ideas", "kind": "journal", "description": "d"}).json()
    assert [h.edited_by for h in _history(session, article.id)] == ["seed", "alice"]
    assert [h.edited_by for h in _history(session, created["id"])] == ["alice"]


# --- versions ------------------------------------------------------------------------------------------------------


def test_scenario_view_history(client: TestClient, session: Session) -> None:
    journal = seed_category(session, "Journal")
    original = journal.description
    assert _patch(client, journal, 1, description="second", change_note="why").status_code == 200
    assert _patch(client, journal, 2, name="Diary", kind="article").status_code == 200
    r = client.get(f"/api/categories/{journal.id}/versions")
    assert r.status_code == 200
    versions = r.json()["items"]
    assert [v["version"] for v in versions] == [1, 2, 3]  # oldest first
    assert all(v["category_id"] == str(journal.id) and v["edited_by"] and v["edited_at"] for v in versions)
    assert [(v["name"], v["kind"], v["description"], v["active"], v["change_note"]) for v in versions] == [
        ("Journal", "journal", original, True, None),
        ("Journal", "journal", "second", True, "why"),
        ("Diary", "article", "second", True, None),
    ]


def test_versions_of_unknown_category(client: TestClient) -> None:
    r = client.get(f"/api/categories/{MISSING}/versions")
    assert (r.status_code, r.json()["code"]) == (404, "not_found")


# --- flagged pending suggestions -----------------------------------------------------------------------------------


def test_scenario_pending_suggestions_flagged_after_an_edit(client: TestClient, session: Session) -> None:
    journal = seed_category(session, "Journal")
    assert _patch(client, journal, 1, description="v2").status_code == 200
    stale_a = make_pending_suggestion(session, journal, category_version=2)
    stale_b = make_pending_suggestion(session, journal, category_version=2)
    make_pending_suggestion(session, journal, category_version=3)  # made after the next edit: not flagged
    session.commit()

    r = _patch(client, journal, 2, description="v3")
    assert r.status_code == 200
    assert (r.json()["flagged"], r.json()["category"]["flagged_count"]) == (2, 2)
    session.expire_all()
    assert _by_name(client)["Journal"]["flagged_count"] == 2
    assert _by_name(client)["Article"]["flagged_count"] == 0
    # nothing is re-tagged automatically, and the suggestions are untouched
    assert session.scalar(select(func.count()).select_from(Job)) == 0
    assert {s.status for s in (stale_a, stale_b)} == {"pending"}
    # a no-op save reports the same count
    again = _patch(client, journal, 3)
    assert (again.json()["changed"], again.json()["flagged"]) == (False, 2)


def test_reviewed_suggestions_are_never_flagged(client: TestClient, session: Session) -> None:
    journal = seed_category(session, "Journal")
    done = make_suggestion(
        session,
        make_transcript(session, make_recording(session), TranscriptStatus.done),
        SuggestionStatus.reviewed,
        category=journal,
        bucket=Bucket.high,
    )
    make_review(session, done, category=journal)
    session.commit()
    assert _patch(client, journal, 1, description="v2").json()["flagged"] == 0


# --- classifier versions -------------------------------------------------------------------------------------------


def _classifier_version(
    session: Session, fingerprint: str, created_at: datetime, snapshot: list[dict[str, Any]]
) -> ClassifierVersion:
    cv = ClassifierVersion(
        fingerprint=fingerprint,
        provider="anthropic",
        model=f"model-{fingerprint[:3]}",
        prompt_template="PROMPT TEMPLATE",
        n_chars=2000,
        schema_version=1,
        category_snapshot=snapshot,
        created_at=created_at,
    )
    session.add(cv)
    session.flush()
    return cv


def test_classifier_versions_newest_first(client: TestClient, session: Session) -> None:
    journal = seed_category(session, "Journal")
    now = datetime.now(UTC)
    snapshot = [
        {
            "key": "C1",
            "category_id": str(journal.id),
            "version": 1,
            "name": "Journal",
            "kind": "journal",
            "description": journal.description,
        }
    ]
    old = _classifier_version(session, "a" * 64, now - timedelta(hours=2), [])
    new = _classifier_version(session, "b" * 64, now - timedelta(hours=1), snapshot)
    session.commit()

    body = client.get("/api/classifier-versions").json()
    assert [v["id"] for v in body["items"]] == [str(new.id), str(old.id)]
    first = body["items"][0]
    assert (first["provider"], first["model"], first["n_chars"], first["schema_version"], first["fingerprint"]) == (
        "anthropic",
        "model-bbb",
        2000,
        1,
        "b" * 64,
    )
    assert first["created_at"]
    assert first["category_snapshot"] == [{**snapshot[0], "category_id": str(journal.id)}]
    assert first["prompt_template"] == "PROMPT TEMPLATE"  # the stored template, so a hash can be rebuilt from it
    assert body["items"][1]["category_snapshot"] == []
    assert body["items"][1]["prompt_template"] == "PROMPT TEMPLATE"
    assert [v["id"] for v in client.get("/api/classifier-versions", params={"limit": 1}).json()["items"]] == [
        str(new.id)
    ]
    assert client.get("/api/classifier-versions", params={"limit": 0}).status_code == 422


def test_no_classifier_versions_yet(client: TestClient) -> None:
    assert client.get("/api/classifier-versions").json() == {"items": []}
