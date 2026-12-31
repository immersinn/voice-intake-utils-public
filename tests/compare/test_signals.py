# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare signals` (task 7.2a): the figures per production model version, the counting rules and the file."""

import ast
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import typer
from db_helpers import make_recording, make_review, make_suggestion, make_transcript, seed_category
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from compare.conftest import DataDirs
from voiceintake.compare import manifest as manifest_mod
from voiceintake.compare import signals as signals_mod
from voiceintake.compare.errors import NO_COMPARISONS_DIR, RUN_NOT_FOUND
from voiceintake.compare.signals import percentile, signals_command
from voiceintake.db.enums import Bucket, ReviewAction, SuggestionStatus, TranscriptStatus
from voiceintake.db.models import Base, Category, Recording

SENTINEL = "zebracorn"
A = ("model-a", "v1")
B = ("model-b", "v2")
NOW = datetime(2026, 12, 5, tzinfo=UTC)


def _app() -> typer.Typer:
    app = typer.Typer()
    app.command()(signals_command)
    return app


def _run(data_dirs: DataDirs) -> str:
    run_id = str(uuid.uuid7())
    (data_dirs.comparisons / run_id).mkdir()
    (data_dirs.comparisons / run_id / "sample.json").write_text("{}", encoding="utf-8")
    return run_id


def _signals(data_dirs: DataDirs, run_id: str | None = None) -> dict[str, Any]:
    run_id = run_id or _run(data_dirs)
    result = CliRunner().invoke(_app(), [run_id])
    assert result.exit_code == 0, result.output
    return json.loads((data_dirs.comparisons / run_id / "signals.json").read_text(encoding="utf-8"))


def _group(content: dict[str, Any], model: tuple[str, str]) -> dict[str, Any]:
    (found,) = [g for g in content["groups"] if (g["model_name"], g["model_version"]) == model]
    return found


def _t(
    session: Session,
    model: tuple[str | None, str | None] = A,
    status: TranscriptStatus = TranscriptStatus.done,
    rec: Recording | None = None,
    **kw: Any,
) -> Any:
    kw.setdefault("engine", "parakeet")
    transcript = make_transcript(
        session, rec or make_recording(session), status, model_name=model[0], model_version=model[1], **kw
    )
    session.commit()
    return transcript


def _s(session: Session, transcript: Any, bucket: Bucket = Bucket.high, **kw: Any) -> Any:
    suggestion = make_suggestion(session, transcript, SuggestionStatus.reviewed, bucket=bucket, **kw)
    session.commit()
    return suggestion


def _r(session: Session, suggestion: Any, action: ReviewAction, **kw: Any) -> Any:
    review = make_review(session, suggestion, action, **kw)
    session.commit()
    return review


def test_one_model_has_all_figures(session: Session, data_dirs: DataDirs) -> None:
    for status, rtf, bucket, conf, repairs in [
        (TranscriptStatus.done, 0.1, Bucket.high, 0.9, 0),
        (TranscriptStatus.done, 0.2, Bucket.low, 0.5, 1),
        (TranscriptStatus.done, 0.3, Bucket.new, None, 2),
        (TranscriptStatus.failed, None, None, None, 0),
    ]:
        transcript = _t(session, status=status, rtf=rtf)
        if bucket:
            _s(session, transcript, bucket, confidence=conf, repair_attempts=repairs)
    _t(session, status=TranscriptStatus.running, rtf=9.0)  # does not count
    content = _signals(data_dirs)
    assert content["schema_version"] == 1
    assert uuid.UUID(content["run_id"])
    (group,) = content["groups"]
    assert group["transcription"] == {
        "transcripts": 4,
        "failed": 1,
        "failure_rate": 0.25,
        "rtf_rows": 3,
        "rtf_median": pytest.approx(0.2),
        "rtf_p90": pytest.approx(0.28),
    }
    tagging = group["tagging"]
    assert tagging["suggestions"] == 3
    assert {b: v["share"] for b, v in tagging["buckets"].items()} == pytest.approx(
        {"high": 1 / 3, "low": 1 / 3, "new": 1 / 3}
    )
    assert tagging["mean_confidence"] == pytest.approx(0.7)
    assert tagging["repaired_share"] == pytest.approx(2 / 3)


def test_two_model_versions_make_two_groups(session: Session, data_dirs: DataDirs) -> None:
    _t(session, A, rtf=0.1)
    _t(session, B, rtf=0.5)
    _t(session, B, TranscriptStatus.failed)
    _t(session, ("model-a", "v0"))
    content = _signals(data_dirs)
    assert [(g["model_name"], g["model_version"]) for g in content["groups"]] == [("model-a", "v0"), A, B]
    assert _group(content, A)["transcription"]["transcripts"] == 1
    assert _group(content, B)["transcription"]["failure_rate"] == 0.5


def test_retranscribed_recording_counts_with_its_suggestion(session: Session, data_dirs: DataDirs) -> None:
    rec = make_recording(session)
    old = _t(session, A, TranscriptStatus.superseded, rec=rec, version=1)
    new = _t(session, B, rec=rec, version=2)
    _r(session, _s(session, old), ReviewAction.accept)
    _s(session, new).status = SuggestionStatus.pending.value
    session.commit()
    content = _signals(data_dirs)
    for model, reviews in ((A, 1), (B, 0)):
        group = _group(content, model)
        assert group["transcription"]["transcripts"] == 1
        assert group["tagging"]["suggestions"] == 1
        assert group["review"]["reviews"] == reviews


def test_undone_discard_in_discard_and_override_rates(session: Session, data_dirs: DataDirs) -> None:
    category = seed_category(session)
    transcript = _t(session)
    _r(session, _s(session, transcript), ReviewAction.change, category=category)
    _r(session, _s(session, transcript), ReviewAction.accept, category=category)
    _r(session, _s(session, transcript), ReviewAction.discard, undone_at=NOW, transcript_issue=True)
    review = _group(_signals(data_dirs), A)["review"]
    assert review["override_rate"] == 0.5
    assert review["discard_rate"] == 0.0
    assert review["transcript_issue_rate"] == 0.0
    assert review["reviews"] == 2


def test_fake_rows_are_excluded(session: Session, data_dirs: DataDirs) -> None:
    _t(session, A)
    fake_engine = _t(session, ("anything", "1"), engine="fake")
    fake_model = _t(session, ("fake", "1"))
    _t(session, (None, None), engine="fake")
    for t in (fake_engine, fake_model):
        _r(session, _s(session, t), ReviewAction.change)
    content = _signals(data_dirs)
    assert [(g["model_name"], g["model_version"]) for g in content["groups"]] == [A]
    assert content["transcripts_without_model_name"] == 0


def test_group_without_reviews_has_null_rates(session: Session, data_dirs: DataDirs) -> None:
    _s(session, _t(session))
    review = _group(_signals(data_dirs), A)["review"]
    assert review["reviews"] == 0
    assert review["discard_rate"] is None
    assert review["override_rate"] is None
    assert review["transcript_issue_rate"] is None
    assert all(v["override_rate"] is None for v in [*review["by_bucket"].values(), *review["by_method"].values()])


def test_null_rtf_rows(session: Session, data_dirs: DataDirs) -> None:
    _t(session, A, rtf=None)
    _t(session, B, rtf=None)
    _t(session, B, rtf=0.4)
    content = _signals(data_dirs)
    none = _group(content, A)["transcription"]
    assert (none["rtf_rows"], none["rtf_median"], none["rtf_p90"]) == (0, None, None)
    some = _group(content, B)["transcription"]
    assert (some["rtf_rows"], some["rtf_median"], some["rtf_p90"]) == (1, 0.4, 0.4)


def test_null_model_name_outside_groups(session: Session, data_dirs: DataDirs) -> None:
    _t(session, A)
    unnamed = [_t(session, (None, None)), _t(session, (None, "x"), TranscriptStatus.failed)]
    _t(session, (None, None), TranscriptStatus.running)
    _r(session, _s(session, unnamed[0]), ReviewAction.change)
    content = _signals(data_dirs)
    assert content["transcripts_without_model_name"] == 2
    assert [(g["model_name"], g["model_version"]) for g in content["groups"]] == [A]
    assert _group(content, A)["review"]["reviews"] == 0


def test_overrides_by_bucket_and_method(session: Session, data_dirs: DataDirs) -> None:
    category = seed_category(session)
    transcript = _t(session)
    for bucket, action, method in [
        (Bucket.high, ReviewAction.accept, "single"),
        (Bucket.high, ReviewAction.change, "bulk"),
        (Bucket.low, ReviewAction.reject_new, "single"),
        (Bucket.new, ReviewAction.accept_new, "single"),
        (Bucket.new, ReviewAction.discard, "single"),
    ]:
        _r(session, _s(session, transcript, bucket), action, method=method, category=category)
    review = _group(_signals(data_dirs), A)["review"]
    assert review["override_rate"] == 0.5
    assert review["discard_rate"] == 0.2
    assert {b: v["override_rate"] for b, v in review["by_bucket"].items()} == {"high": 0.5, "low": 1.0, "new": 0.0}
    assert review["by_bucket"]["new"]["reviews"] == 1  # the discard is not a non-discard review
    assert {m: (v["reviews"], v["overrides"]) for m, v in review["by_method"].items()} == {
        "single": (3, 1),
        "bulk": (1, 1),
    }


def test_transcript_issue_rate(session: Session, data_dirs: DataDirs) -> None:
    transcript = _t(session)
    _r(session, _s(session, transcript), ReviewAction.accept, transcript_issue=True)
    _r(session, _s(session, transcript), ReviewAction.discard, transcript_issue=True)
    _r(session, _s(session, transcript), ReviewAction.accept)
    _r(session, _s(session, transcript), ReviewAction.accept)
    assert _group(_signals(data_dirs), A)["review"]["transcript_issue_rate"] == 0.5


def test_run_folder_missing_exits_2_and_writes_nothing(session: Session, data_dirs: DataDirs) -> None:
    run_id = str(uuid.uuid7())
    result = CliRunner().invoke(_app(), [run_id])
    assert result.exit_code == 2
    assert result.stderr.startswith(f"{RUN_NOT_FOUND}: ")
    assert list(data_dirs.comparisons.iterdir()) == []
    (data_dirs.comparisons / run_id).mkdir()  # a folder without sample.json is no run either
    assert CliRunner().invoke(_app(), [run_id]).exit_code == 2
    assert list((data_dirs.comparisons / run_id).iterdir()) == []


def test_a_run_folder_linked_outside_the_root_exits_2_and_writes_nothing(
    session: Session, data_dirs: DataDirs, tmp_path_factory: pytest.TempPathFactory
) -> None:
    run_id = _run(data_dirs)
    outside = tmp_path_factory.mktemp("outside") / "copy"
    (data_dirs.comparisons / run_id).rename(outside)
    (data_dirs.comparisons / run_id).symlink_to(outside, target_is_directory=True)
    result = CliRunner().invoke(_app(), [run_id])
    assert result.exit_code == 2
    assert result.stderr.startswith(f"{RUN_NOT_FOUND}: ")
    assert sorted(p.name for p in outside.iterdir()) == ["sample.json"]


def test_missing_comparisons_root_exits_2(session: Session, data_dirs: DataDirs) -> None:
    data_dirs.comparisons.rmdir()
    result = CliRunner().invoke(_app(), [str(uuid.uuid7())])
    assert result.exit_code == 2
    assert result.stderr.startswith(f"{NO_COMPARISONS_DIR}: ")


def test_a_new_run_replaces_the_file_and_failure_keeps_it(
    session: Session, data_dirs: DataDirs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _t(session)
    run_id = _run(data_dirs)
    first = _signals(data_dirs, run_id)
    _t(session)
    assert _signals(data_dirs, run_id)["groups"][0]["transcription"]["transcripts"] == 2
    target = data_dirs.comparisons / run_id / "signals.json"
    before = target.read_text(encoding="utf-8")

    def boom(src: object, dst: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(manifest_mod.os, "replace", boom)
    result = CliRunner().invoke(_app(), [run_id])
    assert result.exit_code != 0
    assert target.read_text(encoding="utf-8") == before
    assert sorted(p.name for p in target.parent.iterdir()) == ["sample.json", "signals.json"]
    assert first["run_id"] == run_id


def test_sentinel_text_reaches_no_output(session: Session, data_dirs: DataDirs) -> None:
    category = Category(name=SENTINEL, kind="regular", description=SENTINEL, origin="user")
    session.add(category)
    session.commit()
    transcript = _t(session)
    suggestion = _s(session, transcript, rationale=SENTINEL, proposed_category={"name": SENTINEL})
    _r(session, suggestion, ReviewAction.change, category=category, note=SENTINEL)
    run_id = _run(data_dirs)
    result = CliRunner().invoke(_app(), [run_id])
    assert result.exit_code == 0
    raw = (data_dirs.comparisons / run_id / "signals.json").read_text(encoding="utf-8")
    assert SENTINEL not in raw + result.output + result.stderr
    assert _group(json.loads(raw), A)["review"]["reviews"] == 1


def test_no_table_changes(session: Session, migrated_engine: Engine, data_dirs: DataDirs) -> None:
    category = seed_category(session)
    transcript = _t(session, rtf=0.2)
    _r(session, _s(session, transcript), ReviewAction.change, category=category)

    def snapshot() -> dict[str, Any]:
        with migrated_engine.connect() as conn:
            return {t.name: (len(rows := _digest(conn, t)), hash(tuple(rows))) for t in Base.metadata.sorted_tables}

    def _digest(conn: Any, table: Any) -> list[str]:
        return sorted(repr(tuple(row)) for row in conn.execute(select(table)))

    before = snapshot()
    _signals(data_dirs)
    assert snapshot() == before


def test_the_command_reads_in_a_read_only_transaction(
    session: Session, data_dirs: DataDirs, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []
    real = signals_mod.read_only_session

    def spy(s: Session) -> Session:
        seen.append(True)
        return real(s)

    monkeypatch.setattr(signals_mod, "read_only_session", spy)
    _signals(data_dirs)
    assert seen == [True]


def test_percentile_is_linear_interpolation() -> None:
    assert percentile([], 0.5) is None
    assert percentile([5.0], 0.9) == 5.0
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5
    assert percentile([4.0, 1.0, 3.0, 2.0], 0.9) == pytest.approx(3.7)


def test_module_imports_no_compare_extra_library() -> None:
    tree = ast.parse(Path(signals_mod.__file__).read_text(encoding="utf-8"))
    names = {
        n.split(".")[0]
        for node in ast.walk(tree)
        for n in (
            [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else []
        )
    }
    assert not names & {"torch", "transformers", "faster_whisper"}
