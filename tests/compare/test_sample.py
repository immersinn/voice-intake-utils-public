# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare sample` (task 3.3): the draw, its groups, the file it writes and what it must not touch."""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from db_helpers import assign, make_recording, make_review, make_suggestion, make_transcript, seed_category
from sqlalchemy import Engine, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from compare.conftest import DataDirs
from voiceintake.compare import sample as sample_mod
from voiceintake.compare.errors import NO_BASELINE, NO_COMPARISONS_DIR, RUN_NOT_FOUND, CompareError
from voiceintake.compare.sample import (
    SampleInvalid,
    baseline_identity,
    draw_sample,
    load_sample,
    read_only_session,
    sample_command,
    write_sample,
)
from voiceintake.config import Settings
from voiceintake.db.enums import ReviewAction, SuggestionStatus, TranscriptStatus
from voiceintake.db.models import Base, Recording

SENTINEL = "zebracadabra"
NAME, VERSION = baseline_identity()


def _make(
    session: Session,
    dirs: DataDirs,
    *,
    model: str = NAME,
    version: str = VERSION,
    engine: str = "parakeet",
    json_file: bool = True,
    json_version: str | None = None,
    audio: bool = True,
    duration: Any = 12.5,
    **rec_kw: Any,
) -> Recording:
    rec = make_recording(session, **rec_kw)
    make_transcript(session, rec, TranscriptStatus.done, engine=engine, model_name=model, model_version=version)
    if json_file:
        payload = {
            "recording_id": str(rec.id),
            "engine": engine,
            "model": model,
            "model_version": json_version or version,
            "duration_s": duration,
            "segments": [{"start": 0.0, "end": 1.0, "text": SENTINEL, "words": []}],
        }
        (dirs.transcripts / f"{rec.id}.json").write_text(json.dumps(payload), encoding="utf-8")
        front = (
            f'---\nrecording_id: "{rec.id}"\noriginal_name: "{rec.original_name}"\n---\n\n# x\n\n[00:00] {SENTINEL}\n'
        )
        (dirs.transcripts / f"{rec.id}.md").write_text(front, encoding="utf-8")
    if audio:
        (dirs.raw / f"{rec.id}.mp3").write_bytes(f"audio-{rec.id}".encode())
    session.commit()
    return rec


def _review(session: Session, rec: Recording, action: ReviewAction = ReviewAction.accept, **kw: Any) -> None:
    transcript = rec_transcript(session, rec)
    suggestion = make_suggestion(session, transcript, SuggestionStatus.reviewed)
    if action is ReviewAction.accept:
        review = assign(session, rec, suggestion, seed_category(session))
        for key, value in kw.items():
            setattr(review, key, value)
    else:
        review = make_review(session, suggestion, action, **kw)
        rec.assigned_review_id = review.id
    session.commit()


def rec_transcript(session: Session, rec: Recording) -> Any:
    from sqlalchemy import select

    from voiceintake.db.models import Transcript

    return session.scalars(select(Transcript).where(Transcript.recording_id == rec.id)).one()


def _draw(session: Session, settings: Settings, run_id: uuid.UUID | None = None, **kw: Any) -> dict[str, Any]:
    run_id = run_id or uuid.uuid7()
    try:
        return draw_sample(read_only_session(session), settings, run_id, **kw)
    finally:
        session.rollback()


def _ids(content: dict[str, Any]) -> list[str]:
    return [r["recording_id"] for r in content["recordings"]]


def test_baseline_identity_is_the_int8_parakeet_the_baseline_was_made_with() -> None:
    assert NAME == "nvidia/parakeet-tdt-0.6b-v3"
    assert VERSION == "sha256:1495e91b59d7fc53"


def test_same_run_id_same_sample(session: Session, settings: Settings, data_dirs: DataDirs) -> None:
    for _ in range(8):
        _make(session, data_dirs)
    run_id = uuid.uuid7()
    first = _draw(session, settings, run_id, limit=4)
    second = _draw(session, settings, run_id, limit=4)
    assert _ids(first) == _ids(second)
    assert len(_ids(first)) == 4
    assert first["seed"] == second["seed"]
    other = {tuple(_ids(_draw(session, settings, uuid.uuid7(), limit=4))) for _ in range(6)}
    assert len(other | {tuple(_ids(first))}) > 1  # another run id changes the draw


def test_groups_order_reviewed_first_discarded_last(session: Session, settings: Settings, data_dirs: DataDirs) -> None:
    now = datetime.now(UTC)
    discarded = _make(session, data_dirs, discarded_at=now)
    plain = _make(session, data_dirs)
    reviewed = _make(session, data_dirs)
    _review(session, reviewed)
    undone = _make(session, data_dirs)  # a discard that was undone: not discarded, no live assignment
    _review(session, undone, ReviewAction.discard, undone_at=now)
    undone.assigned_review_id = None
    session.commit()
    content = _draw(session, settings, limit=10)
    groups = {r["recording_id"]: r["group"] for r in content["recordings"]}
    assert groups == {
        str(reviewed.id): "reviewed",
        str(plain.id): "other",
        str(undone.id): "other",
        str(discarded.id): "discarded",
    }
    assert _ids(content)[0] == str(reviewed.id)
    assert _ids(content)[-1] == str(discarded.id)
    assert content["groups"]["reviewed"] == {"qualifying": 1, "sampled": 1}
    assert content["groups"]["other"] == {"qualifying": 2, "sampled": 2}
    assert content["groups"]["discarded"] == {"qualifying": 1, "sampled": 1}
    limited = _draw(session, settings, limit=1)
    assert _ids(limited) == [str(reviewed.id)]


def test_review_of_another_transcript_is_not_reviewed(
    session: Session, settings: Settings, data_dirs: DataDirs
) -> None:
    rec = _make(session, data_dirs)
    suggestion = make_suggestion(
        session, make_transcript(session, rec, TranscriptStatus.superseded, engine="old"), SuggestionStatus.reviewed
    )
    assign(session, rec, suggestion, seed_category(session))
    session.commit()
    assert _draw(session, settings)["recordings"][0]["group"] == "other"


def test_discard_review_and_undone_assignment_are_not_reviewed(
    session: Session, settings: Settings, data_dirs: DataDirs
) -> None:
    discard = _make(session, data_dirs)
    _review(session, discard, ReviewAction.discard)
    undone = _make(session, data_dirs)
    _review(session, undone, undone_at=datetime.now(UTC))
    groups = {r["recording_id"]: r["group"] for r in _draw(session, settings)["recordings"]}
    assert groups == {str(discard.id): "other", str(undone.id): "other"}


def test_fakes_are_excluded_and_not_counted(session: Session, settings: Settings, data_dirs: DataDirs) -> None:
    good = _make(session, data_dirs)
    _make(session, data_dirs, engine="fake")
    _make(session, data_dirs, model="fake", version="1")
    content = _draw(session, settings)
    assert _ids(content) == [str(good.id)]
    assert content["qualifying"] == 1
    assert content["left_out_other_model"] == 0


def test_other_model_and_other_version_are_left_out_and_counted(
    session: Session, settings: Settings, data_dirs: DataDirs
) -> None:
    good = _make(session, data_dirs)
    _make(session, data_dirs, model="nvidia/parakeet-tdt-0.6b-v2", version="sha256:aaaaaaaaaaaaaaaa")
    _make(session, data_dirs, version="sha256:0000000000000000")  # same name, other version
    content = _draw(session, settings)
    assert _ids(content) == [str(good.id)]
    assert content["left_out_other_model"] == 2
    assert content["qualifying"] == 1


def test_missing_files_do_not_qualify(session: Session, settings: Settings, data_dirs: DataDirs) -> None:
    good = _make(session, data_dirs)
    superseded = _make(session, data_dirs, json_file=False)
    (data_dirs.transcripts / "_superseded").mkdir()
    (data_dirs.transcripts / "_superseded" / f"{superseded.id}.json").write_text("{}", encoding="utf-8")
    _make(session, data_dirs, audio=False)
    _make(session, data_dirs, json_version="sha256:ffffffffffffffff")  # sidecar disagrees with the row
    _make(session, data_dirs, duration="long")
    broken = _make(session, data_dirs)
    (data_dirs.transcripts / f"{broken.id}.json").write_text("not json", encoding="utf-8")
    not_object = _make(session, data_dirs)
    (data_dirs.transcripts / f"{not_object.id}.json").write_text("[]", encoding="utf-8")
    content = _draw(session, settings)
    assert _ids(content) == [str(good.id)]
    assert content["left_out_other_model"] == 0


def test_recording_fields_and_original_name_fallback(session: Session, settings: Settings, data_dirs: DataDirs) -> None:
    rec = _make(session, data_dirs, original_name="261110_0900.mp3")
    no_md = _make(session, data_dirs, original_name="261110_1000.mp3")
    (data_dirs.transcripts / f"{no_md.id}.md").unlink()
    bad_md = _make(session, data_dirs, original_name="261110_1100.mp3")
    (data_dirs.transcripts / f"{bad_md.id}.md").write_text("no front matter", encoding="utf-8")
    content = _draw(session, settings)
    by_id = {r["recording_id"]: r for r in content["recordings"]}
    entry = by_id[str(rec.id)]
    assert entry["audio_file"] == f"{rec.id}.mp3"
    assert entry["audio_sha256"] == hashlib.sha256(f"audio-{rec.id}".encode()).hexdigest()
    assert entry["duration_s"] == 12.5
    assert entry["original_name"] == "261110_0900.mp3"
    assert by_id[str(no_md.id)]["original_name"] == "261110_1000.mp3"
    assert by_id[str(bad_md.id)]["original_name"] == "261110_1100.mp3"
    assert content["baseline"] == {"model_name": NAME, "model_version": VERSION, "engine": "parakeet"}


def test_explicit_recordings_replace_the_draw(session: Session, settings: Settings, data_dirs: DataDirs) -> None:
    recs = [_make(session, data_dirs) for _ in range(4)]
    wanted = [recs[3].id, recs[1].id, recs[3].id]
    content = _draw(session, settings, limit=1, recordings=wanted)
    assert _ids(content) == [str(recs[3].id), str(recs[1].id)]
    assert content["explicit_recordings"] is True
    assert content["qualifying"] == 4


def test_explicit_recording_without_baseline_exits_2_and_writes_nothing(
    session: Session, settings: Settings, data_dirs: DataDirs
) -> None:
    other = _make(session, data_dirs, version="sha256:0000000000000000")
    result = CliRunner().invoke(_app(), ["--recording", str(other.id)])
    assert result.exit_code == 2
    assert result.stderr.startswith(f"{NO_BASELINE}: ")
    assert str(other.id) in result.stderr
    assert list(data_dirs.comparisons.iterdir()) == []


def test_missing_comparisons_root_exits_2(session: Session, settings: Settings, data_dirs: DataDirs) -> None:
    _make(session, data_dirs)
    data_dirs.comparisons.rmdir()
    result = CliRunner().invoke(_app(), [])
    assert result.exit_code == 2
    assert result.stderr.startswith(f"{NO_COMPARISONS_DIR}: ")
    assert not data_dirs.comparisons.exists()


def _app() -> Any:
    import typer

    app = typer.Typer()
    app.command()(sample_command)
    return app


def test_command_writes_a_text_free_sample(session: Session, settings: Settings, data_dirs: DataDirs) -> None:
    rec = _make(session, data_dirs)
    result = CliRunner().invoke(_app(), ["--limit", "5"])
    assert result.exit_code == 0, result.output
    (run_dir,) = data_dirs.comparisons.iterdir()
    assert uuid.UUID(run_dir.name).version == 7
    assert f"run id: {run_dir.name}" in result.stdout
    assert [p.name for p in run_dir.iterdir()] == ["sample.json"]
    raw = (run_dir / "sample.json").read_text(encoding="utf-8")
    assert SENTINEL not in raw
    loaded = load_sample(run_dir / "sample.json")
    assert loaded.run_id == run_dir.name
    assert loaded.limit == 5
    assert [r.recording_id for r in loaded.recordings] == [str(rec.id)]
    assert loaded.baseline_model_version == VERSION
    assert loaded.qualifying == 1
    assert loaded.group_counts["other"] == {"qualifying": 1, "sampled": 1}


def test_command_rejects_a_zero_limit(settings: Settings, data_dirs: DataDirs) -> None:
    assert CliRunner().invoke(_app(), ["--limit", "0"]).exit_code == 2


def test_nothing_in_the_database_changes(
    session: Session, migrated_engine: Engine, settings: Settings, data_dirs: DataDirs
) -> None:
    rec = _make(session, data_dirs)
    _review(session, rec)
    _make(session, data_dirs, discarded_at=datetime.now(UTC))

    def snapshot() -> dict[str, Any]:
        with migrated_engine.connect() as conn:
            return {
                t.name: sorted(repr(tuple(row)) for row in conn.execute(select(t))) for t in Base.metadata.sorted_tables
            }

    before = snapshot()
    assert CliRunner().invoke(_app(), []).exit_code == 0
    assert snapshot() == before


def test_the_session_is_read_only(session: Session, data_dirs: DataDirs) -> None:
    read_only_session(session)
    with pytest.raises(DBAPIError):
        make_recording(session)
    session.rollback()


def test_write_sample_cleans_up_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(src: object, dst: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(sample_mod.os, "replace", boom)
    with pytest.raises(OSError, match="disk"):
        write_sample(tmp_path, uuid.uuid7(), {"a": 1})
    assert list(tmp_path.iterdir()) == []


def _valid(tmp_path: Path) -> dict[str, Any]:
    run_id = uuid.uuid7()
    path = write_sample(
        tmp_path,
        run_id,
        {
            "schema_version": 1,
            "run_id": str(run_id),
            "created_at": "2026-11-23T00:00:00+00:00",
            "baseline": {"model_name": NAME, "model_version": VERSION, "engine": "parakeet"},
            "limit": 20,
            "explicit_recordings": False,
            "seed": 1,
            "groups": {g: {"qualifying": 0, "sampled": 0} for g in ("reviewed", "other", "discarded")},
            "qualifying": 0,
            "left_out_other_model": 0,
            "recordings": [],
        },
    )
    return json.loads(path.read_text(encoding="utf-8")) | {"_path": str(path)}


def test_load_sample_round_trip_and_errors(tmp_path: Path) -> None:
    data = _valid(tmp_path)
    path = Path(data.pop("_path"))
    assert load_sample(path).recordings == ()
    with pytest.raises(CompareError) as missing:
        load_sample(tmp_path / "nope.json")
    assert missing.value.code == RUN_NOT_FOUND

    def write(content: Any) -> Path:
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        return path

    entry = {
        "recording_id": str(uuid.uuid7()),
        "audio_file": "a.mp3",
        "audio_sha256": "0" * 64,
        "duration_s": 1,
        "original_name": "n.mp3",
        "group": "other",
    }
    assert load_sample(write(data | {"recordings": [entry]})).recordings[0].duration_s == 1.0
    bad_cases: list[Any] = [
        "not json",
        [],
        data | {"schema_version": 2},
        {k: v for k, v in data.items() if k != "seed"},
        data | {"seed": True},
        data | {"baseline": []},
        data | {"groups": {"reviewed": {"qualifying": 0, "sampled": 0}}},
        data | {"groups": data["groups"] | {"other": {"qualifying": 0}}},
        data | {"recordings": ["x"]},
        data | {"recordings": [entry | {"group": "nope"}]},
        data | {"recordings": [entry | {"recording_id": "not-a-uuid"}]},
        data | {"recordings": [entry | {"audio_sha256": 1}]},
    ]
    for case in bad_cases:
        with pytest.raises(SampleInvalid):
            load_sample(write(case))
    path.unlink()
    path.mkdir()
    with pytest.raises(SampleInvalid):
        load_sample(path)
