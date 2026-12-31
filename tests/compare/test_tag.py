# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare tag` (task 7.1a; spec `downstream-signals`, design D16, rows 73 to 76).

Seeded rows in the test database, hand-written run files in tmp dirs and a scripted chat model. Every text that must
never leave the process carries the sentinel word `zebracorn`: segments, hypotheses, snapshot names and descriptions, a
reviewer note, the scripted rationale and the proposed category.
"""

import copy
import hashlib
import importlib
import json
import logging
import os
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from db_helpers import make_recording, make_transcript, seed_category
from langchain_core.exceptions import (
    ModelAuthenticationError,
    ModelInvalidRequestError,
    ModelNotFoundError,
    ModelRefusalError,
)
from pydantic import SecretStr, ValidationError
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session
from tagging.fake_llm import ScriptedChatModel, Step, auth_rejected, classification, rate_limited
from typer.testing import CliRunner

from compare.conftest import DataDirs
from voiceintake import telemetry
from voiceintake.cli import app
from voiceintake.compare import manifest as mf
from voiceintake.compare import paths, registry
from voiceintake.compare import tag as tag_mod
from voiceintake.compare.errors import (
    BASELINE_COPY_MISMATCH,
    CLASSIFIER_UNAVAILABLE,
    INPUT_MISMATCH,
    LLM_AUTH_FAILED,
    MANIFEST_INVALID,
    NO_HYPOTHESIS,
    NO_INPUT_HASH,
    PROVIDER_FAILING,
    RUN_NOT_FOUND,
    RUN_NOT_STARTED,
    SAMPLE_INVALID,
    SCHEMA_VERSION_CHANGED,
    CompareError,
)
from voiceintake.compare.sample import SCHEMA_VERSION as SAMPLE_SCHEMA
from voiceintake.compare.sample import baseline_identity
from voiceintake.compare.tag import FAILED, SPLIT, SUMMARY_FILE, TAGS_FILE, execute_tag, majority, make_chat_model
from voiceintake.compare.tag_input import DISCARDED, NEW_LABEL, NO_REVIEW, REVIEW_ON_OTHER_TRANSCRIPT, SNAPSHOT_FIELDS
from voiceintake.config import Settings, get_settings
from voiceintake.db.enums import ReviewAction, SuggestionStatus, TranscriptStatus
from voiceintake.db.models import Base, Category, ClassifierVersion, Recording, Review, TagSuggestion, Transcript
from voiceintake.tagging.prompt import PROMPT_TEMPLATE, assign_keys, category_snapshot, input_sha256, render_messages
from voiceintake.tagging.prompt import transcript_text as production_text
from voiceintake.tagging.schema import CategoryOption

SENTINEL = "zebracorn"
NAME, VERSION = baseline_identity()
BASE = registry.BASELINE_KEY
CAND1, CAND2 = (e.key for e in registry.CANDIDATES[:2])
CLASSIFIER_MODEL = "classifier-model-x"
runner = CliRunner()
JOURNAL, ARTICLE, VOICEINTAKE = "Journal", "Article", "VoiceIntake"


@dataclass
class Rec:
    id: str
    recording: Recording
    suggestion: TagSuggestion
    review: Review
    version: ClassifierVersion
    keys: dict[str, str]  # category name -> key in the stored snapshot


@dataclass
class Env:
    session: Session
    settings: Settings
    dirs: DataDirs
    models: list[str]
    run_id: str = field(default_factory=lambda: str(uuid.uuid7()))
    recs: list[Rec] = field(default_factory=list)

    @property
    def keys(self) -> list[str]:
        return [BASE, *self.models]

    @property
    def run_dir(self) -> Path:
        return self.dirs.comparisons / self.run_id

    def options(self, suffix: str = "") -> list[CategoryOption]:
        found = [seed_category(self.session, n) for n in (JOURNAL, ARTICLE, VOICEINTAKE)]
        return [CategoryOption(c.id, c.version, c.name + suffix, c.kind, c.description + suffix) for c in found]

    def add(
        self,
        *,
        action: ReviewAction = ReviewAction.change,
        final: str | None = JOURNAL,
        method: str = "single",
        folder: str | None = "Thoughts",
        segments: list[str] | None = None,
        hyp_text: dict[str, str] | None = None,
        input_hash: str | None = "ok",
        snapshot: Callable[[list[dict[str, Any]]], Any] | None = None,
        suffix: str = "",
        schema_version: int = 1,
        n_chars: int = 40,
        assign: bool = True,
        undone: bool = False,
        discarded: bool = False,
        other_transcript: bool = False,
        json_file: bool = True,
        note: str | None = None,
        provider: str = "anthropic",
        created_at: datetime | None = None,
    ) -> Rec:
        s = self.session
        rec = make_recording(s, source_folder=folder, discarded_at=datetime.now(UTC) if discarded else None)
        ident = {"engine": "parakeet", "model_name": NAME, "model_version": VERSION}
        path = self.dirs.transcripts / f"{rec.id}.json"
        old = None
        if other_transcript:
            old = make_transcript(s, rec, TranscriptStatus.superseded, version=1, **ident)
        done = make_transcript(
            s, rec, TranscriptStatus.done, version=2 if old else 1, json_path=str(path) if json_file else None, **ident
        )
        texts = segments or [f"a note about gardening {SENTINEL}"]
        payload = {"recording_id": str(rec.id), "segments": [{"start": 0, "end": 1, "text": t} for t in texts]}
        if json_file:
            path.write_text(json.dumps(payload), encoding="utf-8")
        options = self.options(suffix)
        stored = category_snapshot(assign_keys(sorted(options, key=lambda c: str(c.id))))
        stored_for_hash = copy.deepcopy(stored)
        if snapshot is not None:
            stored = snapshot(stored)
        version = ClassifierVersion(
            fingerprint=uuid.uuid4().hex + uuid.uuid4().hex,
            provider=provider,
            model=CLASSIFIER_MODEL,
            prompt_template=PROMPT_TEMPLATE,
            n_chars=n_chars,
            schema_version=schema_version,
            category_snapshot=stored,
        )
        s.add(version)
        s.flush()
        digest = {
            "ok": input_sha256(
                render_messages(PROMPT_TEMPLATE, n_chars, stored_for_hash, folder, production_text(payload))
            ),
            "wrong": "0" * 64,
            None: None,
        }[input_hash]
        journal = seed_category(s, JOURNAL)
        suggestion = TagSuggestion(
            transcript_id=(old or done).id,
            classifier_version_id=version.id,
            best_category_id=journal.id,
            best_category_version=journal.version,
            confidence=0.9,
            bucket="high",
            status=SuggestionStatus.reviewed.value,
            input_sha256=digest,
            created_at=created_at or datetime.now(UTC),
        )
        s.add(suggestion)
        s.flush()
        category = seed_category(s, final) if final else None
        review = Review(
            suggestion_id=suggestion.id,
            action=action.value,
            final_category_id=category.id if category else None,
            final_category_version=category.version if category else None,
            method=method,
            note=note,
            undone_at=datetime.now(UTC) if undone else None,
        )
        s.add(review)
        s.flush()
        if assign:
            rec.assigned_review_id = review.id
        s.commit()
        keys = {e["name"].removesuffix(suffix): e["key"] for e in stored_for_hash}
        record = Rec(str(rec.id), rec, suggestion, review, version, keys)
        self.recs.append(record)
        production = production_text(payload)  # the baseline's copy is the production transcript unless told otherwise
        for key in self.keys:
            default = production if key == BASE else f"{key} hears a note about gardening {SENTINEL}"
            text = (hyp_text or {}).get(key, default)
            self.write_hyp(key, record.id, {"segments": [{"start": 0.0, "end": 1.0, "text": text}]})
        self.save()
        return record

    def write_hyp(self, key: str, rid: str, data: Any) -> None:
        path = paths.hyp_path(self.dirs.comparisons, self.run_id, key, rid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def save(self) -> None:
        self.run_dir.mkdir(exist_ok=True)
        ids = [r.id for r in self.recs]
        sample = {
            "schema_version": SAMPLE_SCHEMA,
            "run_id": self.run_id,
            "created_at": "2026-12-05T10:00:00+00:00",
            "baseline": {"model_name": NAME, "model_version": VERSION, "engine": "parakeet"},
            "limit": 20,
            "explicit_recordings": False,
            "seed": 7,
            "groups": {g: {"qualifying": 1, "sampled": 1} for g in ("reviewed", "other", "discarded")},
            "qualifying": len(ids),
            "left_out_other_model": 0,
            "recordings": [
                {
                    "recording_id": rid,
                    "audio_file": f"{rid}.mp3",
                    "audio_sha256": "0" * 64,
                    "duration_s": 4.0,
                    "original_name": f"REC{i}.mp3",
                    "group": "reviewed",
                }
                for i, rid in enumerate(ids)
            ],
        }
        mf.write_json_atomic(self.run_dir / paths.SAMPLE_FILE, sample)
        pair = {"status": mf.DONE}
        self.manifest: dict[str, Any] = {
            "schema_version": 1,
            "run_id": self.run_id,
            "models": [{"key": k, "family": "f"} for k in self.models],
            "pairs": {k: {rid: dict(pair) for rid in ids} for k in self.models},
        }
        self.save_manifest()

    def save_manifest(self) -> None:
        mf.write_json_atomic(self.run_dir / paths.MANIFEST_FILE, self.manifest)

    def outputs(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.run_dir.iterdir() if p.is_file() and p.name not in _INPUTS}

    def lines(self) -> list[dict[str, Any]]:
        text = (self.run_dir / TAGS_FILE).read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]

    def summary(self) -> dict[str, Any]:
        return json.loads((self.run_dir / SUMMARY_FILE).read_text(encoding="utf-8"))


_INPUTS = {paths.SAMPLE_FILE, paths.MANIFEST_FILE}


@pytest.fixture
def env(session: Session, settings: Settings, data_dirs: DataDirs) -> Env:
    return Env(session, settings, data_dirs, [CAND1])


@dataclass
class Chat:
    model: ScriptedChatModel
    built: list[tuple[str, str]] = field(default_factory=list)


ChatFactory = Callable[[Sequence[Step]], Chat]


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> ChatFactory:
    def install(script: Sequence[Step]) -> Chat:
        scripted = Chat(ScriptedChatModel(script))

        def factory(provider: str, model: str, settings: Settings) -> ScriptedChatModel:
            scripted.built.append((provider, model))
            return scripted.model

        monkeypatch.setattr(tag_mod, "make_chat_model", factory)
        return scripted

    return install


@pytest.fixture
def no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise AssertionError("a chat model was built")

    monkeypatch.setattr(tag_mod, "make_chat_model", refuse)


def bad_request() -> ModelInvalidRequestError:
    """What `ChatAnthropic` raises for an HTTP 400: a provider error that is not retried."""
    return ModelInvalidRequestError(f"400 echoed prompt {SENTINEL}")


def j(rec: Rec, name: str = JOURNAL, conf: float = 0.9, **kw: Any) -> dict[str, Any]:
    return classification(rec.keys[name], conf, **kw)


def run(env: Env, repeats: int = 1, dry_run: bool = False, retries: int = 0) -> tag_mod.TagResult:
    settings = env.settings.model_copy(update={"LLM_TRANSPORT_RETRIES": retries})
    return execute_tag(settings, env.run_id, repeats=repeats, dry_run=dry_run)


def statuses(result: tag_mod.TagResult) -> dict[str, str]:
    return {r["recording_id"]: r["status"] for r in result.summary["recordings"]}


def user_text(chat_model: ScriptedChatModel, call: int) -> str:
    return str(chat_model.calls[call][1].content)


# --- eligibility -------------------------------------------------------------------------------------------------


def test_reviewed_recording_is_eligible_with_its_target(env: Env, no_model: None) -> None:
    rec = env.add(action=ReviewAction.change, final=ARTICLE, method="bulk")
    result = run(env, dry_run=True)
    (entry,) = result.summary["recordings"]
    article = seed_category(env.session, ARTICLE)
    assert entry["status"] == "eligible"
    assert entry["target"] == {
        "category_id": str(article.id),
        "category_version": article.version,
        "proposes_new_category": False,
    }
    assert (entry["review_action"], entry["review_method"]) == ("change", "bulk")
    assert rec.id == entry["recording_id"]


def test_unreviewed_recording_is_no_review(env: Env, no_model: None) -> None:
    rec = env.add(assign=False)
    result = run(env, dry_run=True)
    assert statuses(result) == {rec.id: NO_REVIEW}
    assert result.summary["counts"]["skipped"] == {NO_REVIEW: 1}


def test_undone_assigned_review_is_no_review(env: Env, no_model: None) -> None:
    rec = env.add(undone=True)
    assert statuses(run(env, dry_run=True)) == {rec.id: NO_REVIEW}


def test_assigned_discard_review_and_unknown_recording_are_no_review(env: Env, no_model: None) -> None:
    rec = env.add(action=ReviewAction.discard, final=None)
    env.save()
    sample = json.loads((env.run_dir / paths.SAMPLE_FILE).read_text(encoding="utf-8"))
    ghost = str(uuid.uuid7())
    sample["recordings"].append({**sample["recordings"][0], "recording_id": ghost})
    mf.write_json_atomic(env.run_dir / paths.SAMPLE_FILE, sample)
    assert statuses(run(env, dry_run=True)) == {rec.id: NO_REVIEW, ghost: NO_REVIEW}


def test_discarded_recording(env: Env, no_model: None) -> None:
    rec = env.add(discarded=True)
    assert statuses(run(env, dry_run=True)) == {rec.id: DISCARDED}


def test_review_on_other_transcript(env: Env, no_model: None) -> None:
    rec = env.add(other_transcript=True)
    assert statuses(run(env, dry_run=True)) == {rec.id: REVIEW_ON_OTHER_TRANSCRIPT}


def test_recording_without_a_baseline_transcript_is_review_on_other_transcript(env: Env, no_model: None) -> None:
    rec = env.add()
    env.session.get_one(Transcript, rec.suggestion.transcript_id).model_name = "other"
    env.session.commit()
    assert statuses(run(env, dry_run=True)) == {rec.id: REVIEW_ON_OTHER_TRANSCRIPT}


def test_suggestion_without_an_input_hash_does_not_stop_the_others(env: Env, chat: ChatFactory) -> None:
    bad = env.add(input_hash=None)
    good = env.add()
    scripted = chat([j(good), j(good)])
    result = run(env)
    assert statuses(result) == {bad.id: NO_INPUT_HASH, good.id: "eligible"}
    assert result.exit_code == 0
    assert len(scripted.model.calls) == 2


def test_newer_pending_suggestion_does_not_replace_the_assigned_one(env: Env, no_model: None) -> None:
    rec = env.add(final=ARTICLE)
    later = TagSuggestion(
        transcript_id=rec.suggestion.transcript_id,
        classifier_version_id=rec.version.id,
        bucket="low",
        status=SuggestionStatus.pending.value,
        input_sha256="1" * 64,
        created_at=datetime.now(UTC) + timedelta(hours=1),
    )
    env.session.add(later)
    env.session.commit()
    (entry,) = run(env, dry_run=True).summary["recordings"]
    assert entry["status"] == "eligible"
    assert entry["target"]["category_id"] == str(seed_category(env.session, ARTICLE).id)


def test_accept_new_target_is_a_new_category_and_a_proposal_matches_it(env: Env, chat: ChatFactory) -> None:
    rec = env.add(action=ReviewAction.accept_new, final=None)
    proposal = {"name": "Gardening", "kind": "project", "description": "Plants.", "rationale": "No fit."}
    chat([j(rec, conf=0.4, new_category=proposal), j(rec, conf=0.4, new_category=proposal)])
    result = run(env)
    (entry,) = result.summary["recordings"]
    assert entry["target"] == {"category_id": None, "category_version": None, "proposes_new_category": True}
    assert entry["labels"] == {BASE: NEW_LABEL, CAND1: NEW_LABEL}
    candidate = result.summary["models_summary"][CAND1]["figures"]
    assert candidate["agreement_rate"] == 1.0
    assert candidate["mean_target_confidence"] is None  # accept_new targets have no target category
    assert [line["proposed_new"] for line in env.lines()] == [True, True]


def test_reject_new_target_is_the_chosen_existing_category(env: Env, no_model: None) -> None:
    env.add(action=ReviewAction.reject_new, final=VOICEINTAKE)
    (entry,) = run(env, dry_run=True).summary["recordings"]
    assert entry["target"]["category_id"] == str(seed_category(env.session, VOICEINTAKE).id)


def test_target_as_stored_after_a_category_edit(env: Env, no_model: None) -> None:
    env.add(final=ARTICLE)
    article = seed_category(env.session, ARTICLE)
    stored = article.version
    article.name, article.version = "Essays", stored + 1
    env.session.commit()
    (entry,) = run(env, dry_run=True).summary["recordings"]
    assert entry["target"]["category_id"] == str(article.id)
    assert entry["target"]["category_version"] == stored


# --- the rebuilt input ---------------------------------------------------------------------------------------------


def test_rebuilt_input_matches_and_every_model_is_tagged(env: Env, chat: ChatFactory) -> None:
    env.models = [CAND1, CAND2]
    rec = env.add()
    chat([j(rec)] * 3)
    result = run(env)
    assert result.exit_code == 0
    assert {line["model"] for line in env.lines()} == {BASE, CAND1, CAND2}


def test_rebuilt_input_differs(env: Env, chat: ChatFactory) -> None:
    bad = env.add(input_hash="wrong")
    good = env.add()
    scripted = chat([j(good), j(good)])
    result = run(env)
    assert statuses(result) == {bad.id: INPUT_MISMATCH, good.id: "eligible"}
    assert result.exit_code == 1
    assert len(scripted.model.calls) == 2


@pytest.mark.parametrize("kind", ["missing", "list", "not json", "no path"])
def test_unreadable_baseline_transcript_json_is_input_mismatch(env: Env, no_model: None, kind: str) -> None:
    rec = env.add(json_file=kind != "no path")
    path = env.dirs.transcripts / f"{rec.id}.json"
    if kind == "missing":
        path.unlink()
    elif kind == "list":
        path.write_text("[1, 2]", encoding="utf-8")
    elif kind == "not json":
        path.write_text("{", encoding="utf-8")
    assert statuses(run(env, dry_run=True)) == {rec.id: INPUT_MISMATCH}


def _mutations() -> dict[str, Callable[[list[dict[str, Any]]], Any]]:
    def drop(field_name: str) -> Callable[[list[dict[str, Any]]], Any]:
        return lambda snap: [
            {k: v for k, v in e.items() if k != field_name} if i == 1 else e for i, e in enumerate(snap)
        ]

    def put(field_name: str, value: Any) -> Callable[[list[dict[str, Any]]], Any]:
        return lambda snap: [{**e, field_name: value} if i == 0 else e for i, e in enumerate(snap)]

    cases: dict[str, Callable[[list[dict[str, Any]]], Any]] = {f"no {f}": drop(f) for f in SNAPSHOT_FIELDS}
    cases.update(
        {
            "not a list": lambda snap: {"entries": snap},
            "empty": lambda snap: [],
            "entry not an object": lambda snap: [*snap[:-1], "C3"],
            "version is a string": put("version", "1"),
            "version is a bool": put("version", True),
            "name is a number": put("name", 7),
            "id is not a uuid": put("category_id", "nope"),
            "not in the canonical order": lambda snap: list(reversed(snap)),
        }
    )
    return cases


@pytest.mark.parametrize("kind", list(_mutations()))
def test_malformed_category_snapshot_is_input_mismatch(env: Env, no_model: None, kind: str) -> None:
    rec = env.add(snapshot=_mutations()[kind])
    assert statuses(run(env, dry_run=True)) == {rec.id: INPUT_MISMATCH}


def test_unusable_prompt_template_is_input_mismatch(env: Env, no_model: None) -> None:
    rec = env.add()
    rec.version.prompt_template = "no markers"
    env.session.commit()
    assert statuses(run(env, dry_run=True)) == {rec.id: INPUT_MISMATCH}


def test_excerpt_is_built_from_segments_and_the_md_is_never_opened(
    env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = env.add(
        segments=["alpha   beta\n\ngamma", "  delta    epsilon "],
        hyp_text={
            CAND1: "zeta \n  eta   theta iota kappa lambda mu nu xi omicron pi rho",
        },
        n_chars=20,
    )
    (env.dirs.transcripts / f"{rec.id}.md").write_text("md only words", encoding="utf-8")
    opened: list[str] = []
    real_open = open

    def watching_open(file: Any, *a: Any, **k: Any) -> Any:
        opened.append(str(file))
        return real_open(file, *a, **k)

    monkeypatch.setattr("builtins.open", watching_open)
    monkeypatch.setattr("io.open", watching_open)
    scripted = chat([j(rec)] * 4)
    run(env, repeats=2)
    assert any(p.endswith(".json") for p in opened)  # the watcher sees reads
    assert not [p for p in opened if p.endswith(".md")]
    texts = [user_text(scripted.model, i).split("Transcript:\n")[1] for i in range(4)]
    # calls run one after another: the baseline's two repeats, then the candidate's two
    assert texts[0] == texts[1] == "alpha beta gamma del"
    assert texts[2] == texts[3] == "zeta eta theta iota "
    assert all(len(t) <= 20 for t in texts)
    assert "md only words" not in "".join(user_text(scripted.model, i) for i in range(4))


@pytest.mark.parametrize("folder", [None, "", "   "])
def test_blank_folder_hint_is_unknown(env: Env, chat: ChatFactory, folder: str | None) -> None:
    rec = env.add(folder=folder)
    scripted = chat([j(rec), j(rec)])
    assert run(env).exit_code == 0
    assert "Source folder (weak hint only): unknown" in user_text(scripted.model, 0)


def test_snapshot_is_used_as_stored_without_reading_category_versions(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    journal = seed_category(env.session, JOURNAL)
    journal.name, journal.description, journal.version = "Renamed since", "Edited since", journal.version + 1
    env.session.commit()
    scripted = chat([j(rec), j(rec)])
    statements: list[str] = []

    def record(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:
        statements.append(statement)

    event.listen(Engine, "before_cursor_execute", record)
    try:
        assert run(env).exit_code == 0
    finally:
        event.remove(Engine, "before_cursor_execute", record)
    assert any("categories" in s for s in statements)  # the listener sees this run's queries
    text = user_text(scripted.model, 0) + str(scripted.model.calls[0][0].content)
    assert "Renamed since" not in text and "Edited since" not in text
    assert "Journal (journal)" in text
    assert not [s for s in statements if "category_versions" in s]


def test_model_comes_from_the_classifier_version(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    scripted = chat([j(rec), j(rec)])
    assert env.settings.LLM_MODEL != CLASSIFIER_MODEL
    run(env)
    assert scripted.built == [("anthropic", CLASSIFIER_MODEL)]  # one chat model per classifier version


def test_validator_names_as_of_the_suggestion(env: Env, chat: ChatFactory) -> None:
    """A category a later accept_new review created does not reject its own proposal; a name known then still does."""
    stamp = datetime.now(UTC)
    rec = env.add(created_at=stamp)
    env.session.add(
        Category(
            name="Garden Notes",
            kind="project",
            description="Plants.",
            origin="suggested",
            created_at=stamp + timedelta(hours=1),
        )
    )
    env.session.commit()

    def proposing(name: str) -> dict[str, Any]:
        proposal = {"name": name, "kind": "project", "description": "Plants.", "rationale": "No fit."}
        return j(rec, conf=0.4, new_category=proposal)

    scripted = chat([proposing("garden notes"), proposing("garden notes")])
    result = run(env)
    assert len(scripted.model.calls) == 2  # no repair turn
    assert result.summary["recordings"][0]["labels"] == {BASE: NEW_LABEL, CAND1: NEW_LABEL}
    assert [line["repair_attempts"] for line in env.lines()] == [0, 0]

    # a name that existed when the suggestion was made is still a duplicate: one repair, which gives it up
    scripted = chat([proposing("journal"), j(rec), proposing("journal"), j(rec)])
    run(env)
    assert [line["repair_attempts"] for line in env.lines()] == [1, 1]
    assert len(scripted.model.calls) == 4


# --- the pairs and the run files -----------------------------------------------------------------------------------


def _break_pair(env: Env, kind: str, key: str, rid: str) -> None:
    if kind == "missing hyp":
        paths.hyp_path(env.dirs.comparisons, env.run_id, key, rid).unlink()
    elif kind == "hyp is a list":
        env.write_hyp(key, rid, [1])
    elif kind == "hyp is not json":
        paths.hyp_path(env.dirs.comparisons, env.run_id, key, rid).write_text("{", encoding="utf-8")
    elif kind == "segments null":
        env.write_hyp(key, rid, {"segments": None})
    elif kind == "segments not a list":
        env.write_hyp(key, rid, {"segments": {"text": "x"}})
    elif kind == "segment not an object":
        env.write_hyp(key, rid, {"segments": ["x"]})
    elif kind.startswith("status "):
        env.manifest["pairs"][key][rid]["status"] = kind.removeprefix("status ")
        env.save_manifest()
    elif kind == "no pair":
        del env.manifest["pairs"][key][rid]
        env.save_manifest()


PAIR_KINDS = [
    "missing hyp",
    "hyp is a list",
    "hyp is not json",
    "segments null",
    "segments not a list",
    "segment not an object",
    "status failed",
    "status pending",
    "no pair",
]


@pytest.mark.parametrize("kind", PAIR_KINDS)
def test_unusable_pair_is_no_hypothesis(env: Env, no_model: None, kind: str) -> None:
    rec = env.add()
    env.add()  # keeps another pair of the model in run.json
    _break_pair(env, kind, CAND1, rec.id)
    result = run(env, repeats=3, dry_run=True)
    assert result.summary["counts"]["skipped_pairs"] == {NO_HYPOTHESIS: 1}
    assert result.summary["recordings"][0]["no_hypothesis"] == [CAND1]
    assert result.summary["counts"]["planned_calls"] == 9  # the baseline's pair, then the other recording's two


def test_pairs_of_a_model_that_are_not_an_object_are_no_hypothesis(env: Env, no_model: None) -> None:
    env.models = [CAND1, CAND2]
    env.add()
    env.manifest["pairs"][CAND1] = []
    env.save_manifest()
    result = run(env, repeats=2, dry_run=True)
    assert result.summary["recordings"][0]["no_hypothesis"] == [CAND1]
    assert result.summary["counts"]["planned_calls"] == 4


def test_baseline_without_a_hypothesis_file_is_baseline_copy_mismatch(env: Env, no_model: None) -> None:
    rec = env.add()
    _break_pair(env, "missing hyp", BASE, rec.id)
    assert statuses(run(env, dry_run=True)) == {rec.id: BASELINE_COPY_MISMATCH}


def test_baseline_copy_differing_from_production_is_baseline_copy_mismatch(env: Env, chat: ChatFactory) -> None:
    bad = env.add(hyp_text={BASE: f"another text {SENTINEL}"})
    good = env.add()
    scripted = chat([j(good)] * 2)
    result = run(env)
    assert statuses(result) == {bad.id: BASELINE_COPY_MISMATCH, good.id: "eligible"}
    assert result.exit_code == 1  # after the others
    assert len(scripted.model.calls) == 2
    assert {line["recording_id"] for line in env.lines()} == {good.id}


def test_pairs_without_usable_hypothesis(env: Env, chat: ChatFactory) -> None:
    env.models = [CAND1, CAND2]
    first, second, third = env.add(), env.add(), env.add()
    _break_pair(env, "missing hyp", CAND1, first.id)
    _break_pair(env, "segments null", CAND1, second.id)
    _break_pair(env, "status failed", CAND2, third.id)
    # order: recording, then model; the three broken pairs are left out
    scripted = chat([j(first)] * 6)
    result = run(env)
    assert result.exit_code == 1
    assert result.summary["counts"]["skipped_pairs"] == {NO_HYPOTHESIS: 3}
    assert len(scripted.model.calls) == 6
    assert len(env.lines()) == 6
    per_model = result.summary["models_summary"]
    assert (per_model[CAND1]["pairs_tagged"], per_model[CAND1]["pairs_skipped"]) == (1, 2)
    assert (per_model[CAND2]["pairs_tagged"], per_model[CAND2]["pairs_skipped"]) == (2, 1)


@pytest.mark.parametrize(
    ("kind", "code"),
    [
        ("no sample", RUN_NOT_FOUND),
        ("sample not an object", SAMPLE_INVALID),
        ("sample of another run", SAMPLE_INVALID),
        ("no run.json", RUN_NOT_STARTED),
        ("run.json not an object", RUN_NOT_STARTED),
        ("run.json without pairs", RUN_NOT_STARTED),
        ("run.json of another run", MANIFEST_INVALID),
    ],
)
def test_unusable_run_files_refuse_before_any_model_call(env: Env, no_model: None, kind: str, code: str) -> None:
    env.add()
    sample, manifest = env.run_dir / paths.SAMPLE_FILE, env.run_dir / paths.MANIFEST_FILE
    if kind == "no sample":
        sample.unlink()
    elif kind == "sample not an object":
        sample.write_text("[]", encoding="utf-8")
    elif kind == "sample of another run":
        data = json.loads(sample.read_text(encoding="utf-8"))
        mf.write_json_atomic(sample, {**data, "run_id": str(uuid.uuid7())})
    elif kind == "no run.json":
        manifest.unlink()
    elif kind == "run.json not an object":
        manifest.write_text("[]", encoding="utf-8")
    elif kind == "run.json without pairs":
        mf.write_json_atomic(manifest, {**env.manifest, "pairs": {}})
    else:
        mf.write_json_atomic(manifest, {**env.manifest, "run_id": str(uuid.uuid7())})
    with pytest.raises(CompareError) as err:
        run(env)
    assert err.value.code == code
    assert err.value.exit_code == 2
    assert env.outputs() == {}


@pytest.mark.parametrize("key", ["/home/elsewhere", "../other-run", "..", "", "nested/key", "a\x00b"])
def test_a_model_key_that_is_not_a_folder_name_is_refused(env: Env, no_model: None, key: str) -> None:
    env.add()
    env.manifest["models"].append({"key": key, "family": "f"})
    env.manifest["pairs"][key] = dict.fromkeys(env.manifest["pairs"][CAND1], {"status": mf.DONE})
    env.save_manifest()
    with pytest.raises(CompareError) as err:  # a key names a folder under hyp/; anything else could read other files
        run(env)
    assert (err.value.code, err.value.exit_code) == (MANIFEST_INVALID, 2)
    assert env.outputs() == {}


def test_a_hypothesis_folder_linked_outside_the_run_is_not_read(
    env: Env, chat: ChatFactory, tmp_path_factory: pytest.TempPathFactory
) -> None:
    rec = env.add()
    folder = env.run_dir / paths.HYP_DIRNAME / CAND1
    outside = tmp_path_factory.mktemp("outside") / CAND1
    folder.rename(outside)
    folder.symlink_to(outside, target_is_directory=True)
    scripted = chat([j(rec)])
    result = run(env)
    assert len(scripted.model.calls) == 1  # the baseline only: the linked candidate pair was not read or sent
    assert result.summary["counts"]["skipped_pairs"]["no_hypothesis"] == 1


def test_a_hyp_folder_linked_outside_the_run_is_not_read(
    env: Env, chat: ChatFactory, tmp_path_factory: pytest.TempPathFactory
) -> None:
    env.add()
    hyp = env.run_dir / paths.HYP_DIRNAME
    outside = tmp_path_factory.mktemp("outside") / paths.HYP_DIRNAME
    hyp.rename(outside)
    hyp.symlink_to(outside, target_is_directory=True)
    scripted = chat([])
    run(env)
    assert len(scripted.model.calls) == 0  # no pair was read through the link


def test_a_run_id_that_is_not_a_folder_name_is_run_not_found(env: Env, no_model: None) -> None:
    with pytest.raises(CompareError) as err:
        execute_tag(env.settings, "../elsewhere")
    assert err.value.code == RUN_NOT_FOUND


# --- repeats, labels and the noise floor -------------------------------------------------------------------------


def test_majority_over_successful_repeats() -> None:
    assert majority(["a", "a", "b"]) == "a"
    assert majority(["a", "a", None]) == "a"  # repeats 3: one failure plus two matching
    assert majority(["a", None]) == "a"  # repeats 2: one failure plus one success
    assert majority(["a", "b"]) == SPLIT  # two successes that disagree
    assert majority(["a", None, None]) == "a"  # the one success is all of the successful repeats
    assert majority(["a", "b", "c"]) == SPLIT
    assert majority(["a", "a", "b", "b"]) == SPLIT  # half is not more than half
    assert majority(["a"]) == "a"
    assert majority([None, None]) == FAILED
    assert majority([]) == FAILED


def test_failed_repeats_are_counted_per_pair_and_a_lone_success_decides(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    bad = classification("C9", 0.5)
    chat([bad] * 6 + [j(rec), j(rec), j(rec, ARTICLE), j(rec, VOICEINTAKE)])
    result = run(env, repeats=3)
    journal = str(seed_category(env.session, JOURNAL).id)
    entry = result.summary["recordings"][0]
    assert entry["labels"][BASE] == journal  # one success of three
    assert entry["failed_repeats"] == {BASE: 2, CAND1: 0}
    assert entry["labels"][CAND1] == SPLIT


def test_noise_floor_and_majority_label(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    chat([j(rec), j(rec), j(rec, ARTICLE), j(rec), j(rec), j(rec)])
    result = run(env, repeats=3)
    floor = result.summary["noise_floor"]
    assert floor["baseline_repeat_disagreement"] == 1.0
    assert floor["baseline_recordings_compared"] == 1
    assert floor["baseline_vs_stored_disagreement"] == pytest.approx(1 / 3)  # the stored suggestion says Journal
    journal = str(seed_category(env.session, JOURNAL).id)
    assert result.summary["recordings"][0]["labels"] == {BASE: journal, CAND1: journal}


def test_no_majority_is_split_and_never_matches(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    chat([j(rec)] * 3 + [j(rec, JOURNAL), j(rec, ARTICLE), j(rec, VOICEINTAKE)])
    result = run(env, repeats=3)
    assert result.summary["recordings"][0]["labels"][CAND1] == SPLIT
    figures = result.summary["models_summary"][CAND1]["figures"]
    assert figures["agreement_rate"] == 0.0
    assert figures["differs_from_baseline"] == 1


def test_majority_despite_a_failed_repeat(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    bad = classification("C9", 0.5)
    chat([j(rec), j(rec), bad, bad, bad] + [j(rec)] * 3)
    result = run(env, repeats=3)
    journal = str(seed_category(env.session, JOURNAL).id)
    assert result.summary["recordings"][0]["labels"][BASE] == journal
    assert result.exit_code == 1  # the failed repeat


def test_single_repeat_noise_floor_null(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    chat([j(rec, ARTICLE), j(rec)])
    floor = run(env, repeats=1).summary["noise_floor"]
    assert floor["baseline_repeat_disagreement"] is None
    assert floor["baseline_vs_stored_disagreement"] == 1.0  # still computed


def test_failed_repeats_recorded(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    bad = classification("C9", 0.5)
    chat([rate_limited(), bad, bad, bad, j(rec)] + [j(rec)] * 3)
    result = run(env, repeats=3)
    assert result.exit_code == 1
    baseline = [line for line in env.lines() if line["model"] == BASE]
    assert [line["error_code"] for line in baseline] == ["llm_unavailable", "invalid_output", None]
    assert [line["status"] for line in baseline] == ["failed", "failed", "tagged"]
    assert baseline[0]["category_id"] is None and baseline[1]["category_id"] is None
    assert baseline[1]["repair_attempts"] == 2
    assert baseline[1]["input_tokens"] == 300  # the three paid calls
    assert [line["error_code"] for line in env.lines() if line["model"] == CAND1] == [None] * 3
    per_model = result.summary["models_summary"][BASE]
    assert (per_model["repeats_tagged"], per_model["repeats_failed"], per_model["pairs_tagged"]) == (1, 2, 1)


def test_provider_error_fails_only_that_repeat(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    chat([bad_request(), j(rec), j(rec)] + [j(rec)] * 3)
    result = run(env, repeats=3)
    assert result.exit_code == 1  # the run went on, the files are written
    baseline = [line for line in env.lines() if line["model"] == BASE]
    assert [line["error_code"] for line in baseline] == ["provider_error", None, None]
    assert baseline[0]["status"] == "failed" and baseline[0]["category_id"] is None
    assert [line["error_code"] for line in env.lines() if line["model"] == CAND1] == [None] * 3
    journal = str(seed_category(env.session, JOURNAL).id)
    assert result.summary["recordings"][0]["labels"][BASE] == journal  # 2 of 3 requested repeats
    assert result.summary["counts"]["failed_repeats"] == 1
    assert all(SENTINEL not in raw.decode() for raw in env.outputs().values())


def test_two_failed_recordings_in_a_row_stop_the_run(env: Env, chat: ChatFactory) -> None:
    env.add()
    env.add()
    (env.run_dir / TAGS_FILE).write_text("earlier\n", encoding="utf-8")
    failing = [bad_request(), ModelRefusalError(f"refused {SENTINEL}"), bad_request()] * 2  # both pairs of the first
    failing += [ModelRefusalError("r"), bad_request(), bad_request()] * 2  # and of the second recording
    scripted = chat(failing)
    with pytest.raises(CompareError) as err:
        run(env, repeats=3)
    assert (err.value.code, err.value.exit_code) == (PROVIDER_FAILING, 2)
    assert SENTINEL not in str(err.value)
    assert len(scripted.model.calls) == 12  # noqa: PLR2004 -- stopped after the second recording whose every call failed
    assert env.outputs() == {TAGS_FILE: b"earlier\n"}  # nothing written, the earlier file kept
    chat([bad_request(), ModelRefusalError(f"refused {SENTINEL}"), bad_request()] * 4)
    result = runner.invoke(app, ["compare", "tag", env.run_id])
    assert result.exit_code == 2
    assert PROVIDER_FAILING in result.output


@pytest.mark.parametrize("first", [rate_limited, bad_request], ids=["unavailable_first", "provider_error_first"])
def test_unavailable_recordings_count_towards_the_stop(env: Env, chat: ChatFactory, first: Callable[[], Any]) -> None:
    env.add()
    env.add()
    (env.run_dir / TAGS_FILE).write_text("earlier\n", encoding="utf-8")
    scripted = chat([first()] + [rate_limited()] * 11)
    with pytest.raises(CompareError) as err:
        run(env, repeats=3)
    assert (err.value.code, err.value.exit_code) == (PROVIDER_FAILING, 2)
    assert len(scripted.model.calls) == 12  # noqa: PLR2004 -- an outage stops the run after two failed recordings
    assert env.outputs() == {TAGS_FILE: b"earlier\n"}  # nothing written, the earlier file kept


def test_one_excerpt_the_provider_always_refuses_does_not_stop_the_run(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    chat([ModelRefusalError("r"), bad_request(), bad_request()] + [j(rec)] * 3)  # the baseline pair fails every repeat
    result = run(env, repeats=3)
    assert result.exit_code == 1  # the run went on and wrote its files
    assert result.summary["counts"]["failed_repeats"] == 3  # noqa: PLR2004 -- the baseline pair's three repeats
    assert len(env.lines()) == 6  # noqa: PLR2004 -- both pairs were called and written
    assert {line["model"] for line in env.lines() if line["status"] == "tagged"} == {CAND1}


def test_one_recording_refused_for_every_model_does_not_stop_the_run(env: Env, chat: ChatFactory) -> None:
    first = env.add()
    second = env.add()
    # the content of the first recording is refused for the baseline and the candidate alike; the next one is tagged
    chat([ModelRefusalError("r"), bad_request(), bad_request()] * 2 + [j(second)] * 6)
    result = run(env, repeats=3)
    assert result.exit_code == 1
    assert len(env.lines()) == 12  # noqa: PLR2004 -- every pair of both recordings was called and written
    failed = {line["recording_id"] for line in env.lines() if line["error_code"] == "provider_error"}
    assert failed == {first.id}


def test_a_run_whose_every_call_failed_stops_with_one_recording(env: Env, chat: ChatFactory) -> None:
    rec = env.add()  # one recording can never make two in a row; the run must still not replace earlier results
    chat([j(rec)] * 6)
    run(env, repeats=3)
    before = env.outputs()
    assert set(before) == {TAGS_FILE, SUMMARY_FILE}
    scripted = chat([bad_request(), rate_limited(), ModelRefusalError("r")] * 2)
    with pytest.raises(CompareError) as err:
        run(env, repeats=3)
    assert (err.value.code, err.value.exit_code) == (PROVIDER_FAILING, 2)
    assert len(scripted.model.calls) == 6  # noqa: PLR2004 -- every call of the run was made
    assert env.outputs() == before  # both earlier files kept
    chat([bad_request(), ModelRefusalError("r"), bad_request()] * 2)  # not retried: the command keeps the retries on
    result = runner.invoke(app, ["compare", "tag", env.run_id])
    assert result.exit_code == 2
    assert PROVIDER_FAILING in result.output
    assert env.outputs() == before


@pytest.mark.parametrize("middle_last", ["success", "invalid_output"])
def test_a_recording_between_failed_ones_resets_the_count(env: Env, chat: ChatFactory, middle_last: str) -> None:
    env.add()
    middle = env.add()
    env.add()
    bad = classification("C9", 0.5)
    last: list[Any] = [j(middle)] if middle_last == "success" else [bad, bad, bad]  # one call: classify, 2 repairs
    chat([bad_request()] * 6 + [bad_request()] * 5 + last + [rate_limited()] * 6)
    result = run(env, repeats=3)
    assert result.exit_code == 1  # recordings 1 and 3 failed every call, but not in a row: the run completed
    assert len(env.lines()) == 18  # noqa: PLR2004 -- 3 recordings x 2 models x 3 repeats, all written


def test_an_invalid_output_resets_the_unavailable_count(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    bad = classification("C9", 0.5)
    chat([rate_limited(), bad, bad, bad, rate_limited(), j(rec)] + [j(rec)] * 3)
    result = run(env, repeats=3)
    assert result.exit_code == 1  # the run went on: invalid_output is about one excerpt, not the provider
    baseline = [line["error_code"] for line in env.lines() if line["model"] == BASE]
    assert baseline == ["llm_unavailable", "invalid_output", "llm_unavailable"]


def test_a_success_resets_the_provider_error_count(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    # the errors alternate with successes, also across the pairs: baseline error, ok, error | candidate ok, error, ok
    chat([bad_request(), j(rec), rate_limited(), j(rec), bad_request(), j(rec)])
    result = run(env, repeats=3)
    assert result.exit_code == 1
    assert result.summary["counts"]["failed_repeats"] == 3  # noqa: PLR2004 -- the three scripted failures
    assert len(env.lines()) == 6  # noqa: PLR2004 -- every call was made and written


class _WithStatus(Exception):  # noqa: N818 -- stands for a provider SDK exception: it carries an HTTP status
    status_code = 400


class _WithResponse(Exception):  # noqa: N818 -- an SDK exception that carries its response
    def __init__(self) -> None:
        super().__init__("x")
        self.response = type("Response", (), {"status_code": 422})()


@pytest.mark.parametrize("raised", [_WithStatus(), _WithResponse()])
def test_an_exception_with_an_http_status_is_a_provider_error(env: Env, chat: ChatFactory, raised: Exception) -> None:
    rec = env.add()
    chat([raised, j(rec), j(rec)] + [j(rec)] * 3)
    run(env, repeats=3)
    assert [line["error_code"] for line in env.lines()][:3] == ["provider_error", None, None]


@pytest.mark.parametrize("raised", [KeyError("k"), TypeError("t"), AssertionError("a"), RuntimeError("r")])
def test_a_code_error_is_not_a_provider_error(env: Env, chat: ChatFactory, raised: Exception) -> None:
    rec = env.add()
    (env.run_dir / TAGS_FILE).write_text("earlier\n", encoding="utf-8")
    chat([j(rec), raised, j(rec)] + [j(rec)] * 3)
    with pytest.raises(type(raised)):
        run(env, repeats=3)
    assert env.outputs() == {TAGS_FILE: b"earlier\n"}  # the run ended: nothing written
    chat([j(rec), raised, j(rec)] + [j(rec)] * 3)
    result = runner.invoke(app, ["compare", "tag", env.run_id])
    assert result.exit_code == 2
    assert f"tag failed unexpectedly ({type(raised).__name__}); tags-summary.json was not updated" in result.output


def test_pair_with_every_repeat_failed_is_left_out_of_the_figures(env: Env, chat: ChatFactory) -> None:
    first, second = env.add(), env.add()
    bad = classification("C9", 0.5)
    chat(
        [bad] * 6  # first: both baseline repeats fail (invalid output, three calls each)
        + [j(first)] * 2  # first: candidate
        + [j(second)] * 2  # second: baseline
        + [j(second, ARTICLE)] * 2  # second: candidate disagrees with the review and the baseline
    )
    result = run(env, repeats=2)
    assert result.exit_code == 1
    summary = result.summary
    assert summary["recordings"][0]["labels"] == {BASE: "failed", CAND1: str(seed_category(env.session, JOURNAL).id)}
    baseline = summary["models_summary"][BASE]
    assert (baseline["pairs_failed"], baseline["pairs_tagged"], baseline["repeats_failed"]) == (1, 1, 2)
    assert baseline["figures"]["recordings"] == 1
    assert baseline["figures"]["agreement_rate"] == 1.0  # only the second recording
    candidate = summary["models_summary"][CAND1]
    assert candidate["figures"]["recordings"] == 2
    assert candidate["figures"]["agreement_rate"] == 0.5
    assert candidate["figures"]["differs_from_baseline"] == 1  # the first has no baseline label to differ from
    floor = summary["noise_floor"]
    assert floor["baseline_recordings_compared"] == 1 and floor["baseline_repeats_compared"] == 2
    # a candidate's failed pair is left out of its own figures too
    chat([j(first)] * 2 + [bad] * 6 + [j(second)] * 4)
    other = run(env, repeats=2).summary["models_summary"][CAND1]
    assert other["pairs_failed"] == 1 and other["figures"]["recordings"] == 1


def test_unsupported_provider_on_a_later_version_refuses_before_any_call(
    env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = env.add(), env.add(provider="nonesuch")
    scripted = chat([j(first)] * 2 + [j(second)] * 2)
    scripted_factory = tag_mod.make_chat_model

    def factory(provider: str, model: str, settings: Settings) -> ScriptedChatModel:
        if provider == "nonesuch":
            raise ValueError(f"Unsupported model_provider={provider!r} {SENTINEL}")
        return scripted_factory(provider, model, settings)  # type: ignore[return-value]

    monkeypatch.setattr(tag_mod, "make_chat_model", factory)
    with pytest.raises(CompareError) as err:
        run(env)
    assert (err.value.code, err.value.exit_code) == (CLASSIFIER_UNAVAILABLE, 2)
    assert SENTINEL not in str(err.value)
    assert scripted.model.calls == []  # not a single call was made
    assert env.outputs() == {}


def test_credentials_rejected(env: Env, chat: ChatFactory) -> None:
    env.add()
    (env.run_dir / TAGS_FILE).write_text("earlier\n", encoding="utf-8")
    chat([auth_rejected()])
    with pytest.raises(CompareError) as err:
        run(env)
    assert (err.value.code, err.value.exit_code) == (LLM_AUTH_FAILED, 2)
    assert env.outputs() == {TAGS_FILE: b"earlier\n"}


def test_unknown_model_is_classifier_unavailable(env: Env, chat: ChatFactory) -> None:
    env.add()
    (env.run_dir / TAGS_FILE).write_text("earlier\n", encoding="utf-8")
    chat([ModelNotFoundError(f"no such model {SENTINEL}")])
    with pytest.raises(CompareError) as err:
        run(env)
    assert (err.value.code, err.value.exit_code) == (CLASSIFIER_UNAVAILABLE, 2)
    assert SENTINEL not in str(err.value)
    assert env.outputs() == {TAGS_FILE: b"earlier\n"}


@pytest.mark.parametrize("provider", ["nonesuch", "fake"])
def test_unknown_provider_is_classifier_unavailable(env: Env, provider: str) -> None:
    env.add(provider=provider)
    with pytest.raises(CompareError) as err:  # the real factory: init_chat_model refuses the provider
        run(env)
    assert (err.value.code, err.value.exit_code) == (CLASSIFIER_UNAVAILABLE, 2)
    assert env.outputs() == {}


@pytest.mark.parametrize(
    ("raised", "code"),
    [(ModelAuthenticationError(SENTINEL), LLM_AUTH_FAILED), (ValueError(SENTINEL), CLASSIFIER_UNAVAILABLE)],
)
def test_factory_failures_name_the_type_only(
    env: Env, monkeypatch: pytest.MonkeyPatch, raised: Exception, code: str
) -> None:
    env.add()

    def failing(*_a: object, **_k: object) -> None:
        raise raised

    monkeypatch.setattr(tag_mod, "make_chat_model", failing)
    with pytest.raises(CompareError) as err:
        run(env)
    assert err.value.code == code
    assert SENTINEL not in str(err.value)


def test_schema_version_changed(env: Env, no_model: None) -> None:
    env.add(schema_version=0)
    for dry in (False, True):
        with pytest.raises(CompareError) as err:
            run(env, dry_run=dry)
        assert (err.value.code, err.value.exit_code) == (SCHEMA_VERSION_CHANGED, 2)
    assert env.outputs() == {}


def test_chat_model_factory_uses_the_given_provider_and_model(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    seen: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def fake_init(*args: Any, **kwargs: Any) -> str:
        seen.append((args, kwargs))
        return "chat"

    monkeypatch.setattr(tag_mod, "init_chat_model", fake_init)
    assert make_chat_model("anthropic", "some-model", settings) == "chat"
    keyed = settings.model_copy(update={"ANTHROPIC_API_KEY": SecretStr("sk-test")})
    make_chat_model("anthropic", "some-model", keyed)
    make_chat_model("other", "m2", keyed)
    (args, kwargs), (_a2, with_key), (_a3, other) = seen
    assert args == ("some-model",)
    assert kwargs["model_provider"] == "anthropic"
    assert kwargs["max_retries"] == 0
    assert "api_key" not in kwargs
    assert with_key["api_key"] == "sk-test"
    assert "api_key" not in other


# --- results ------------------------------------------------------------------------------------------------------


def test_summary_figures(env: Env, chat: ChatFactory) -> None:
    single = env.add(method="single")
    bulk = env.add(method="bulk")
    chat(
        [
            j(single), j(single, conf=0.9),  # baseline and candidate match on the single one
            j(bulk), classification(bulk.keys[ARTICLE], 0.8, alternatives=[(bulk.keys[JOURNAL], 0.3)]),
        ]
    )  # fmt: skip
    summary = run(env).summary
    candidate = summary["models_summary"][CAND1]
    assert candidate["figures"]["agreement_rate"] == 0.5
    assert candidate["by_method"]["single"]["agreement_rate"] == 1.0
    assert candidate["by_method"]["bulk"]["agreement_rate"] == 0.0
    assert candidate["figures"]["differs_from_baseline"] == 1
    assert (
        candidate["by_method"]["single"]["differs_from_baseline"],
        candidate["by_method"]["bulk"]["differs_from_baseline"],
    ) == (0, 1)
    assert candidate["figures"]["mean_target_confidence"] == pytest.approx(0.6)  # 0.9 as best, 0.3 as alternative
    assert candidate["by_method"]["bulk"]["mean_target_confidence"] == pytest.approx(0.3)
    baseline = summary["models_summary"][BASE]
    assert baseline["figures"]["agreement_rate"] == 1.0
    assert baseline["figures"]["differs_from_baseline"] is None
    assert summary["input_tokens"] == 400 and summary["output_tokens"] == 80
    assert candidate["input_tokens"] == 200


def test_confidence_to_target_is_zero_when_the_model_lists_it_nowhere(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    chat([j(rec), j(rec, VOICEINTAKE, 0.7, alternatives=[(rec.keys[ARTICLE], 0.2)])])
    figures = run(env).summary["models_summary"][CAND1]["figures"]
    assert figures["mean_target_confidence"] == 0.0
    assert figures["agreement_rate"] == 0.0


def test_figures_name_their_recording_count(env: Env, chat: ChatFactory) -> None:
    single, bulk = env.add(method="single"), env.add(method="bulk")
    _break_pair(env, "missing hyp", CAND1, bulk.id)  # the candidate has no hypothesis for the bulk recording
    chat([j(single)] * 2 + [j(bulk)])
    models = run(env).summary["models_summary"]
    assert models[BASE]["figures"]["recordings"] == 2
    assert models[CAND1]["figures"]["recordings"] == 1
    assert (models[BASE]["by_method"]["bulk"]["recordings"], models[CAND1]["by_method"]["bulk"]["recordings"]) == (1, 0)
    assert models[CAND1]["by_method"]["single"]["recordings"] == 1


def test_accept_new_targets_are_left_out_of_the_confidence_mean(env: Env, chat: ChatFactory) -> None:
    new = env.add(action=ReviewAction.accept_new, final=None)
    plain = env.add()
    proposal = {"name": "Gardening", "kind": "project", "description": "Plants.", "rationale": "No fit."}
    chat(
        [j(new, conf=0.2, new_category=proposal), j(new, conf=0.2, new_category=proposal), j(plain), j(plain, conf=0.5)]
    )
    figures = run(env).summary["models_summary"][CAND1]["figures"]
    assert figures["mean_target_confidence"] == pytest.approx(0.5)  # the accept_new recording adds no value
    assert figures["agreement_rate"] == 1.0


def test_calls_run_one_after_another(env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = env.add(), env.add()
    scripted = chat([j(first)] * 4 + [j(second)] * 4)
    active = {"now": 0, "max": 0}
    real = ScriptedChatModel._answer

    def watched(self: ScriptedChatModel, schema: Any, messages: Any) -> Any:
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        time.sleep(0.005)
        try:
            return real(self, schema, messages)
        finally:
            active["now"] -= 1

    monkeypatch.setattr(ScriptedChatModel, "_answer", watched)
    run(env, repeats=2)
    assert active["max"] == 1
    sent = [user_text(scripted.model, i) for i in range(8)]
    owner = [BASE if "hears" not in t else CAND1 for t in sent]
    assert owner == [BASE, BASE, CAND1, CAND1] * 2  # per recording: the baseline's repeats, then the candidate's


def test_a_method_without_recordings_has_null_rates(env: Env, chat: ChatFactory) -> None:
    rec = env.add(method="single")
    chat([j(rec), j(rec)])
    bulk = run(env).summary["models_summary"][CAND1]["by_method"]["bulk"]
    assert bulk == {
        "recordings": 0,
        "agreement_rate": None,
        "differs_from_baseline": None,
        "mean_target_confidence": None,
    }


def test_results_are_text_free_and_complete(env: Env, chat: ChatFactory) -> None:
    rec = env.add(note=SENTINEL)
    chat([j(rec, alternatives=[(rec.keys[ARTICLE], 0.2)], rationale=SENTINEL)] * 2)
    run(env)
    (line, _other) = env.lines()
    assert set(line) == {
        "model", "recording_id", "repeat", "status", "error_code", "category_id", "category_version", "confidence",
        "bucket", "proposed_new", "repair_attempts", "input_tokens", "output_tokens", "alternatives",
    }  # fmt: skip
    assert line["bucket"] == "high" and line["confidence"] == 0.9
    assert (line["input_tokens"], line["output_tokens"], line["repair_attempts"]) == (100, 20, 0)
    assert set(line["alternatives"][0]) == {"category_id", "category_version", "confidence"}
    assert all(SENTINEL not in raw.decode() for raw in env.outputs().values())


def test_interrupted_run_keeps_earlier_files(env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = env.add()
    chat([j(rec)] * 2)
    run(env)
    before = env.outputs()
    assert set(before) == {TAGS_FILE, SUMMARY_FILE}
    chat([j(rec)] * 2)

    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("interrupted")

    monkeypatch.setattr(tag_mod, "_summary", broken)
    with pytest.raises(RuntimeError):
        run(env)
    assert env.outputs() == before
    assert not list(env.run_dir.glob("*.tmp")) and not list(env.run_dir.glob(".*.tmp"))


def test_failed_rename_keeps_earlier_files_and_leaves_no_temp_file(
    env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = env.add()
    chat([j(rec)] * 2)
    run(env)
    before = env.outputs()
    chat([j(rec)] * 2)

    def fail(_src: object, _dst: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk"):
        run(env)
    assert env.outputs() == before
    assert not list(env.run_dir.glob(".*.tmp"))


def _fail_summary_replace(monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.replace

    def flaky(src: Any, dst: Any) -> None:
        if Path(dst).name == SUMMARY_FILE:
            raise OSError(f"disk {SENTINEL}")
        real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)


def test_the_summary_holds_the_sha256_of_tags(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    chat([j(rec)] * 2)
    result = run(env)
    outputs = env.outputs()
    summary = json.loads(outputs[SUMMARY_FILE])
    assert summary["schema_version"] == 2  # noqa: PLR2004 -- schema 2 adds `tags_sha256` (design row 83)
    assert summary["tags_sha256"] == hashlib.sha256(outputs[TAGS_FILE]).hexdigest()
    assert result.summary["tags_sha256"] == summary["tags_sha256"]


def test_a_failed_summary_write_leaves_a_summary_that_does_not_match(
    env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = env.add()
    chat([j(rec)] * 2)
    run(env)
    before = env.outputs()
    chat([j(rec, ARTICLE)] * 2)
    _fail_summary_replace(monkeypatch)
    with pytest.raises(OSError, match="disk"):
        run(env)
    after = env.outputs()
    assert after[SUMMARY_FILE] == before[SUMMARY_FILE]  # the summary is written last and was not updated
    assert after[TAGS_FILE] != before[TAGS_FILE]  # tags.jsonl is this run's
    assert json.loads(after[SUMMARY_FILE])["tags_sha256"] != hashlib.sha256(after[TAGS_FILE]).hexdigest()
    assert not [p for p in env.run_dir.iterdir() if p.name.endswith(".tmp")]


def test_both_texts_are_built_before_the_first_rename(
    env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = env.add()
    chat([j(rec)] * 2)
    run(env)
    before = env.outputs()
    chat([j(rec, ARTICLE)] * 2)
    real = tag_mod._summary

    def unserializable(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {**real(*args, **kwargs), "bad": object()}  # json.dumps raises on it

    monkeypatch.setattr(tag_mod, "_summary", unserializable)
    with pytest.raises(TypeError):
        run(env)
    assert env.outputs() == before  # the summary text failed before tags.jsonl was replaced


def test_a_failed_summary_write_on_a_first_run_leaves_no_summary(
    env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = env.add()
    chat([j(rec)] * 2)
    _fail_summary_replace(monkeypatch)
    with pytest.raises(OSError, match="disk"):
        run(env)
    assert set(env.outputs()) == {TAGS_FILE}  # no summary, so nothing claims these lines
    assert not [p for p in env.run_dir.iterdir() if p.name.endswith(".tmp")]


def test_a_failed_summary_write_is_reported(env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = env.add()
    chat([j(rec)] * 6)  # the command's default: 3 repeats for each of the 2 models
    _fail_summary_replace(monkeypatch)
    result = runner.invoke(app, ["compare", "tag", env.run_id])
    assert result.exit_code == 2
    assert "tag failed unexpectedly (OSError); tags-summary.json was not updated" in result.output
    assert SENTINEL not in result.output


def test_a_new_run_replaces_the_files(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    chat([j(rec)] * 2)
    run(env)
    chat([j(rec, ARTICLE)] * 2)
    run(env)
    assert {line["category_id"] for line in env.lines()} == {str(seed_category(env.session, ARTICLE).id)}


# --- dry run, the command and the process rules ----------------------------------------------------------------


def _many(env: Env, count: int = 20, without_hash: int = 2) -> None:
    env.models = [e.key for e in registry.CANDIDATES]
    assert len(env.keys) == 6
    for i in range(count):
        env.add(input_hash=None if i < without_hash else "ok")


def test_dry_run_counts_calls_and_writes_nothing(env: Env, no_model: None, settings: Settings) -> None:
    _many(env)
    assert settings.ANTHROPIC_API_KEY is None
    result = runner.invoke(app, ["compare", "tag", env.run_id, "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "18 eligible of 20 recordings" in result.output
    assert f"skipped {NO_INPUT_HASH}: 2" in result.output
    assert "324 planned calls for 3 repeats" in result.output
    assert env.outputs() == {}
    assert "tags_sha256" not in execute_tag(settings, env.run_id, dry_run=True).summary  # no file, so no hash


def test_dry_run_refuses_an_unknown_provider(env: Env, no_model: None) -> None:
    env.add(provider="nonesuch")
    with pytest.raises(CompareError) as err:  # the real provider check, without a key and without a client call
        run(env, dry_run=True)
    assert (err.value.code, err.value.exit_code) == (CLASSIFIER_UNAVAILABLE, 2)
    result = runner.invoke(app, ["compare", "tag", env.run_id, "--dry-run"])
    assert result.exit_code == 2
    assert result.output.startswith(f"{CLASSIFIER_UNAVAILABLE}: ")
    assert env.outputs() == {}


@pytest.mark.parametrize(
    ("raised", "supported"),
    [
        (ImportError("missing package"), False),
        (RuntimeError("no key"), True),
        (ValueError("Unsupported provider"), False),
        (ValueError("a reworded refusal"), False),  # decided by type, not by the message
        (ValidationError.from_exception_data("Client", []), True),  # the client class was found
    ],
)
def test_provider_check_reads_what_the_factory_says(
    monkeypatch: pytest.MonkeyPatch, raised: Exception, supported: bool
) -> None:
    def failing(*_a: object, **_k: object) -> None:
        raise raised

    monkeypatch.setattr(tag_mod, "init_chat_model", failing)
    assert tag_mod._provider_supported("p") is supported  # noqa: SLF001 -- the outcomes of the factory


@pytest.mark.parametrize("provider", ["", "  "])
def test_a_blank_provider_is_unsupported(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    def never(*_a: object, **_k: object) -> None:
        raise AssertionError("the factory was asked")

    monkeypatch.setattr(tag_mod, "init_chat_model", never)
    assert tag_mod._provider_supported(provider) is False  # noqa: SLF001 -- a blank name is never a provider


def test_dry_run_without_api_key(env: Env, no_model: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    env.add()
    assert get_settings().ANTHROPIC_API_KEY is None
    result = runner.invoke(app, ["compare", "tag", env.run_id, "--dry-run", "--repeats", "2"])
    assert result.exit_code == 0, result.output
    assert "4 planned calls for 2 repeats" in result.output


def test_dry_run_still_reports_mismatches_with_exit_0(env: Env, no_model: None) -> None:
    env.add(input_hash="wrong")
    result = runner.invoke(app, ["compare", "tag", env.run_id, "--dry-run"])
    assert result.exit_code == 0
    assert f"skipped {INPUT_MISMATCH}: 1" in result.output


def test_command_prints_counts_calls_tokens_and_the_noise_floor(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    chat([j(rec)] * 6)
    result = runner.invoke(app, ["compare", "tag", env.run_id])
    assert result.exit_code == 0, result.output
    assert "1 eligible of 1 recordings" in result.output
    assert "calls: 6 (0 failed repeats)" in result.output
    assert "tokens: 600 in, 120 out" in result.output
    assert "noise floor: baseline repeat disagreement 0.000, baseline vs stored suggestion 0.000" in result.output


def test_command_exit_codes(env: Env, chat: ChatFactory) -> None:
    env.add(input_hash="wrong")
    assert runner.invoke(app, ["compare", "tag", env.run_id]).exit_code == 1
    assert runner.invoke(app, ["compare", "tag", env.run_id, "--repeats", "0"]).exit_code == 2
    chat([auth_rejected()])
    env.add()
    result = runner.invoke(app, ["compare", "tag", env.run_id])
    assert result.exit_code == 2
    assert result.output.startswith(f"{LLM_AUTH_FAILED}: ")


def test_unexpected_error_exits_2_and_writes_nothing(
    env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = env.add()
    chat([j(rec)] * 6)

    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError(f"echoed prompt {SENTINEL}")

    monkeypatch.setattr(tag_mod, "_summary", broken)
    result = runner.invoke(app, ["compare", "tag", env.run_id])
    assert result.exit_code == 2
    assert "tag failed unexpectedly (RuntimeError); tags-summary.json was not updated" in result.output
    assert SENTINEL not in result.output
    assert env.outputs() == {}


def test_nothing_in_the_database_changes(env: Env, chat: ChatFactory, migrated_engine: Engine) -> None:
    rec = env.add()
    for _ in range(3):
        env.add(discarded=True)
    chat([j(rec)] * 2)

    def snapshot() -> dict[str, Any]:
        with migrated_engine.connect() as conn:
            return {
                t.name: sorted(repr(tuple(row)) for row in conn.execute(select(t))) for t in Base.metadata.sorted_tables
            }

    before = snapshot()
    assert run(env).exit_code == 0
    assert snapshot() == before


def test_the_database_session_is_read_only(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    chat([j(rec)] * 2)
    statements: list[str] = []

    def record(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:
        statements.append(statement.lstrip().upper())

    event.listen(Engine, "before_cursor_execute", record)
    try:
        run(env)
    finally:
        event.remove(Engine, "before_cursor_execute", record)
    assert "SET TRANSACTION READ ONLY" in statements  # the first statement of the transaction
    assert not [s for s in statements if s.startswith(("INSERT", "UPDATE", "DELETE"))]


def test_no_content_tracing(env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = env.add()
    chat([j(rec)] * 2)
    called: list[str] = []
    monkeypatch.setattr(telemetry, "instrument_langchain", lambda: called.append("instrument_langchain"))
    assert runner.invoke(app, ["compare", "tag", env.run_id, "--repeats", "1"]).exit_code == 0
    assert called == []


def test_no_telemetry_exporter_is_set_up(env: Env, chat: ChatFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = env.add()
    chat([j(rec)] * 2)
    called: list[str] = []
    monkeypatch.setattr(telemetry, "init_telemetry", lambda *_a, **_k: called.append("init_telemetry"))
    assert runner.invoke(app, ["compare", "tag", env.run_id, "--repeats", "1"]).exit_code == 0
    assert called == []  # no exporter: the graph's tagging signals stay out of production metrics (design row 85)


def test_two_split_labels_count_as_a_difference(env: Env, chat: ChatFactory) -> None:
    rec = env.add()
    chat([j(rec), j(rec, ARTICLE)] * 2)  # baseline and candidate both split 1-1 over two repeats
    result = run(env, repeats=2)
    assert result.summary["models_summary"][CAND1]["figures"]["differs_from_baseline"] == 1  # split is no label


def test_modules_import_without_the_compare_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    for blocked in ("torch", "transformers", "faster_whisper", "ctranslate2", "accelerate"):
        monkeypatch.setitem(sys.modules, blocked, None)
    names = ["voiceintake.compare.tag_input", "voiceintake.compare.tag", "voiceintake.compare.commands"]
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    for name in names:
        importlib.import_module(name)
    assert "torch" not in {m for m, mod in sys.modules.items() if mod is not None}


def test_nothing_with_the_sentinel_reaches_an_output_or_a_message(
    env: Env, chat: ChatFactory, caplog: pytest.LogCaptureFixture
) -> None:
    env.models = [CAND1, CAND2]
    proposal = {"name": f"{SENTINEL} garden", "kind": "project", "description": SENTINEL, "rationale": SENTINEL}
    first = env.add(suffix=f" {SENTINEL}", note=SENTINEL, segments=[f"{SENTINEL} one", SENTINEL])
    second = env.add(suffix=f" {SENTINEL}", note=SENTINEL)
    _break_pair(env, "missing hyp", CAND2, second.id)  # a failing pair
    bad = classification("C9", 0.5, rationale=SENTINEL)  # a failing repeat: unknown key, three times
    chat(
        [j(first, conf=0.3, new_category=proposal, rationale=SENTINEL)] * 3  # first: baseline, candidate 1, candidate 2
        + [j(second, rationale=SENTINEL), bad, bad, bad]  # second: baseline, then candidate 1 fails
    )
    with caplog.at_level(logging.INFO):
        result = runner.invoke(app, ["compare", "tag", env.run_id, "--repeats", "1"])
    assert result.exit_code == 1
    assert "(1 failed repeats)" in result.output
    blobs = [raw.decode() for raw in env.outputs().values()] + [result.output, caplog.text]
    assert all(SENTINEL not in blob for blob in blobs)
    assert set(env.outputs()) == {TAGS_FILE, SUMMARY_FILE}
