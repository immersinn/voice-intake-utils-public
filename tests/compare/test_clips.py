# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare clips` (task 5.3): ranges and padding, WAV format, link filling, idempotence, refusals, no text out.

Run folders come from `test_evaluate.Run`; review files from `review-files`. Audio is synthetic: each recording's file
holds a few bytes (for the hash check) and `decode_audio` is replaced by a counting fake returning a ramp signal.
"""

import hashlib
import json
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from typer.testing import CliRunner, Result

from voiceintake.cli import app
from voiceintake.compare import clips, evaluate, paths, review
from voiceintake.compare.errors import (
    AUDIO_CHANGED,
    DECODE_ERROR,
    KEY_INVALID,
    REVIEW_INVALID,
    SAMPLE_INVALID,
    SPANS_MISSING,
    CompareError,
)
from voiceintake.stt.audio import TARGET_RATE

from .test_evaluate import SENTINEL, Run
from .test_review import LINE_CHAR_IDS, LINE_CHARS, review_path, span_rec, write_real_spans, write_spans

runner = CliRunner()


SECONDS = 10.0


class Fake:
    """A stand-in for `decode_audio`: a ramp of `SECONDS` seconds; records the files it was asked to decode."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.fail: Exception | None = None

    def __call__(self, path: Path, sample_rate: int = TARGET_RATE) -> np.ndarray:
        self.calls.append(Path(path).name)
        if self.fail:
            raise self.fail
        assert sample_rate == TARGET_RATE
        return np.linspace(-0.5, 0.5, int(SECONDS * TARGET_RATE), dtype=np.float32)


@pytest.fixture
def decoder(monkeypatch: pytest.MonkeyPatch) -> Fake:
    fake = Fake()
    monkeypatch.setattr(clips, "decode_audio", fake)
    return fake


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Run:
    made = Run(tmp_path)
    monkeypatch.setattr(clips, "get_settings", lambda: made.settings)
    sample_path = made.dir / paths.SAMPLE_FILE
    sample = json.loads(sample_path.read_text(encoding="utf-8"))
    raw = Path(made.settings.RAW_DATA_DIR)
    raw.mkdir(exist_ok=True)
    for rec in sample["recordings"]:
        data = rec["recording_id"].encode()
        (raw / rec["audio_file"]).write_bytes(data)
        rec["audio_sha256"] = hashlib.sha256(data).hexdigest()
    sample_path.write_text(json.dumps(sample), encoding="utf-8")
    evaluate.execute_metrics(made.settings, made.run_id)
    return made


def span(rid: str, seg: int, start: float, end: float, cls: str = "material", text: str = SENTINEL) -> dict[str, Any]:
    rec = span_rec(rid, seg, 0, start, cls, text)
    rec["end"] = end
    return rec


def fill_nth(path: Path, name: str, nth: int, value: str) -> None:
    """Fill the `nth` (0-based) empty `**name:**` field of a review file."""
    marker = f"**{name}:**\n"
    text = path.read_text(encoding="utf-8")
    pos = -1
    for _ in range(nth + 1):
        pos = text.index(marker, pos + 1)
    path.write_text(text[:pos] + f"**{name}:** {value}\n" + text[pos + len(marker) :], encoding="utf-8")


def setup_files(run: Run, char: str | None = None) -> str:
    """Recording 0: low at 1.0-2.5 (clamps at 0), high at 5-6, unsure at 8.5-9.5 (clamps at the end), a low minor row.

    Recording 1 has only a high-confidence span; recording 2 has no span at all.
    """
    r0, r1 = run.ids[0], run.ids[1]
    text = SENTINEL if char is None else f"{SENTINEL}{char}{SENTINEL}"  # `char`: written as `write_spans` does
    records = [
        span(r0, 0, 1.0, 2.5, text=text),
        span(r0, 1, 5.0, 6.0, text=text),
        span(r0, 2, 8.5, 9.5),
        span(r0, 3, 3.0, 4.0, "minor", text=text),
        span(r1, 0, 1.0, 2.0),
    ]
    if char is None:
        write_spans(run, records)
    else:
        write_real_spans(run.dir / evaluate.SPANS_FILE, records)
    review.execute_review_files(run.settings, run.run_id)
    p0 = review_path(run, r0)
    fill_nth(p0, "Confidence", 0, "low")
    fill_nth(p0, "Confidence", 0, "high")  # the first empty one is now the second section
    fill_nth(p0, "Answer", 1, "a, c")
    fill_nth(p0, "Answer", 1, "unsure")  # the third section
    p0.write_text(
        p0.read_text(encoding="utf-8").replace("|  |  |  |  |  |", "|  | low |  |  |  |", 1), encoding="utf-8"
    )
    fill_nth(review_path(run, r1), "Confidence", 0, "high")
    return r0


def cli(run: Run) -> Result:
    return runner.invoke(app, ["compare", "clips", run.run_id])


def forget_inputs(run: Run) -> None:
    """Drop `key.json`'s input fingerprints (a recording reviewed before task 6.6): `clips` then checks only its index,
    so a test can change `spans.jsonl` under the existing review files."""
    path = run.dir / "key.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["inputs"] = {}
    path.write_text(json.dumps(doc), encoding="utf-8")


def read_wav(path: Path) -> tuple[wave._wave_params, int]:
    with wave.open(str(path), "rb") as handle:
        return handle.getparams(), handle.getnframes()


def snapshot(run: Run) -> dict[str, bytes]:
    return {str(p.relative_to(run.dir)): p.read_bytes() for p in run.dir.rglob("*") if p.is_file()}


def test_clips_ranges_padding_and_format(run: Run, decoder: Fake) -> None:
    r0 = setup_files(run)
    result = clips.execute_clips(run.settings, run.run_id)
    assert (result.written, result.existing, result.links_added, result.low, result.unsure) == (3, 0, 3, 2, 1)
    expected = {  # seconds, with 2 s padding clamped to 0 and to the 10 s of audio
        f"{r0}:0:0": (0.0, 4.5),
        f"{r0}:2:0": (6.5, 10.0),
        f"{r0}:3:0": (1.0, 6.0),
    }
    assert sorted(p.name for p in (run.dir / "clips").glob("*.wav")) == sorted(map(review.clip_name, expected))
    assert not any(":" in p.name for p in (run.dir / "clips").iterdir())  # editors read `:N` as a line (row 67)
    for sid, (first, last) in expected.items():
        params, frames = read_wav(run.dir / "clips" / review.clip_name(sid))
        assert (params.framerate, params.nchannels, params.sampwidth) == (16000, 1, 2)
        assert frames == round(last * TARGET_RATE) - round(first * TARGET_RATE)
    assert not (run.dir / "clips" / review.clip_name(f"{r0}:1:0")).exists()


@pytest.mark.parametrize("char", LINE_CHARS, ids=LINE_CHAR_IDS)
def test_a_span_text_holding_a_line_separator_does_not_split_its_record(run: Run, decoder: Fake, char: str) -> None:
    r0 = setup_files(run, char)
    result = cli(run)
    assert result.exit_code == 0, result.output
    assert sorted(p.name for p in (run.dir / "clips").glob("*.wav")) == sorted(
        review.clip_name(f"{r0}:{seg}:0") for seg in (0, 2, 3)
    )
    assert SENTINEL not in result.output


def test_links_only_for_selected_spans_rest_unchanged(run: Run, decoder: Fake) -> None:
    r0 = setup_files(run)
    path = review_path(run, r0)
    before = path.read_text(encoding="utf-8")
    other = review_path(run, run.ids[1]).read_bytes()
    clips.execute_clips(run.settings, run.run_id)
    after = path.read_text(encoding="utf-8")
    assert review_path(run, run.ids[1]).read_bytes() == other
    assert after == review.set_clips(
        before, r0, {sid: review.clip_link(sid) for sid in (f"{r0}:0:0", f"{r0}:2:0", f"{r0}:3:0")}
    )
    items = {i.span_id: i for i in review.parse_review_file(path).items}
    linked = {sid for sid, item in items.items() if item.clip == review.clip_link(sid)}
    assert linked == {f"{r0}:0:0", f"{r0}:2:0", f"{r0}:3:0"} and items[f"{r0}:1:0"].clip is None
    assert items[f"{r0}:1:0"].answer.labels == ("a", "c") and items[f"{r0}:2:0"].answer.kind == "unsure"
    assert decoder.calls == [f"{r0}.mp3"]  # one decode; recordings 1 and 2 have no selected span


def test_second_run_is_idempotent(run: Run, decoder: Fake) -> None:
    setup_files(run)
    clips.execute_clips(run.settings, run.run_id)
    before = snapshot(run)
    mtimes = {p: p.stat().st_mtime_ns for p in run.dir.rglob("*") if p.is_file()}
    decoder.calls.clear()
    result = clips.execute_clips(run.settings, run.run_id)
    assert (result.written, result.existing, result.links_added) == (0, 3, 0)
    assert decoder.calls == []
    assert snapshot(run) == before
    assert {p: p.stat().st_mtime_ns for p in run.dir.rglob("*") if p.is_file()} == mtimes


def test_existing_clip_gets_its_link_without_decoding(run: Run, decoder: Fake) -> None:
    r0 = setup_files(run)
    clips.execute_clips(run.settings, run.run_id)
    path = review_path(run, r0)
    path.write_text(path.read_text(encoding="utf-8").replace(review.clip_link(f"{r0}:0:0"), "", 1), encoding="utf-8")
    decoder.calls.clear()
    result = clips.execute_clips(run.settings, run.run_id)
    assert (result.written, result.existing, result.links_added) == (0, 3, 1)
    assert decoder.calls == []
    assert review.parse_review_file(path).items[0].clip == review.clip_link(f"{r0}:0:0")


def test_audio_changed_refuses_and_writes_nothing(run: Run, decoder: Fake) -> None:
    r0 = setup_files(run)
    (Path(run.settings.RAW_DATA_DIR) / f"{r0}.mp3").write_bytes(b"changed")
    before = snapshot(run)
    with pytest.raises(CompareError) as err:
        clips.execute_clips(run.settings, run.run_id)
    assert err.value.code == AUDIO_CHANGED and err.value.exit_code == 2
    assert decoder.calls == [] and snapshot(run) == before
    assert not (run.dir / "clips").exists()
    out = cli(run)
    assert out.exit_code == 2 and "audio_changed" in out.output


def test_decode_failure_is_decode_error(run: Run, decoder: Fake) -> None:
    setup_files(run)
    decoder.fail = ValueError(SENTINEL)
    with pytest.raises(CompareError) as err:
        clips.execute_clips(run.settings, run.run_id)
    assert err.value.code == DECODE_ERROR and SENTINEL not in str(err.value) and "ValueError" in str(err.value)


def test_missing_audio_file_is_decode_error(run: Run, decoder: Fake) -> None:
    r0 = setup_files(run)
    (Path(run.settings.RAW_DATA_DIR) / f"{r0}.mp3").unlink()
    with pytest.raises(CompareError) as err:
        clips.execute_clips(run.settings, run.run_id)
    assert err.value.code == DECODE_ERROR and "FileNotFoundError" in str(err.value)


def test_parse_error_refuses_before_any_write(run: Run, decoder: Fake) -> None:
    r0 = setup_files(run)
    bad = review_path(run, run.ids[1])
    bad.write_text(
        bad.read_text(encoding="utf-8").replace("**Confidence:** high", "**Confidence:** sideways"), encoding="utf-8"
    )
    before = snapshot(run)
    out = cli(run)
    assert out.exit_code == 2 and REVIEW_INVALID in out.output and SENTINEL not in out.output
    assert snapshot(run) == before and decoder.calls == [] and not (run.dir / "clips").exists()
    assert r0 in snapshot(run)[f"review/{r0}.md"].decode()


def test_no_review_files_refused(run: Run, decoder: Fake) -> None:
    with pytest.raises(CompareError) as err:
        clips.execute_clips(run.settings, run.run_id)
    assert err.value.code == REVIEW_INVALID and "review-files" in str(err.value)


def test_span_missing_from_spans_file_refused(run: Run, decoder: Fake) -> None:
    setup_files(run)
    forget_inputs(run)
    (run.dir / evaluate.SPANS_FILE).write_text("", encoding="utf-8")
    with pytest.raises(CompareError) as err:
        clips.execute_clips(run.settings, run.run_id)
    assert err.value.code == "spans_missing" and not (run.dir / "clips").exists()


def test_cli_summary_counts_only(run: Run, decoder: Fake) -> None:
    setup_files(run)
    out = cli(run)
    assert out.exit_code == 0, out.output
    assert f"clips {run.run_id}: 3 written, 0 existing, 3 links added (2 low, 1 unsure, 0 out_of_range)" in out.output
    assert SENTINEL not in out.output and "zebra corn" not in out.output


@pytest.mark.parametrize("past", [5.0, 0.5, 0.0])  # 0.5 and 0.0: the padded range still reaches the audio (row 69)
def test_span_past_the_audio_end_writes_no_clip_and_no_link(run: Run, decoder: Fake, past: float) -> None:
    r0 = setup_files(run)
    forget_inputs(run)
    records = [json.loads(line) for line in (run.dir / evaluate.SPANS_FILE).read_text(encoding="utf-8").splitlines()]
    for rec in records:
        if rec["id"] == f"{r0}:2:0":
            rec["start"], rec["end"] = SECONDS + past, SECONDS + past + 1.0
    write_spans(run, records)
    result = clips.execute_clips(run.settings, run.run_id)
    assert (result.written, result.out_of_range) == (2, 1)
    assert not (run.dir / "clips" / review.clip_name(f"{r0}:2:0")).exists()
    items = {i.span_id: i for i in review.parse_review_file(review_path(run, r0)).items}
    assert items[f"{r0}:2:0"].clip is None and result.links_added == 2
    assert not list((run.dir / "clips").glob("*.tmp")) and not list((run.dir / "clips").glob(".*"))
    out = cli(run)
    assert "1 out_of_range" in out.output


def test_links_added_counts_only_changed_values(run: Run, decoder: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_files(run)
    monkeypatch.setattr(clips, "set_clips", lambda text, rid, links: text)
    result = clips.execute_clips(run.settings, run.run_id)
    assert result.written == 3 and result.links_added == 0


@pytest.mark.parametrize("where", ["../escape.mp3", "/etc/hostname"])
def test_audio_path_outside_raw_data_is_refused(run: Run, decoder: Fake, where: str) -> None:
    setup_files(run)
    sample_path = run.dir / paths.SAMPLE_FILE
    doc = json.loads(sample_path.read_text(encoding="utf-8"))
    doc["recordings"][0]["audio_file"] = where
    sample_path.write_text(json.dumps(doc), encoding="utf-8")
    before = snapshot(run)
    with pytest.raises(CompareError) as err:
        clips.execute_clips(run.settings, run.run_id)
    assert err.value.code == SAMPLE_INVALID and err.value.exit_code == 2
    assert decoder.calls == [] and snapshot(run) == before and not (run.dir / "clips").exists()


def test_failed_wav_write_leaves_no_temp_file(run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target_dir = tmp_path / "out"
    target_dir.mkdir()

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk")

    monkeypatch.setattr(clips.os, "replace", boom)
    with pytest.raises(OSError):
        clips._write_wav(target_dir / "x.wav", np.zeros(10, dtype=np.float32))
    assert list(target_dir.iterdir()) == []
    monkeypatch.undo()
    clips._write_wav(target_dir / "x.wav", np.zeros(10, dtype=np.float32))
    assert [p.name for p in target_dir.iterdir()] == ["x.wav"]


def test_crlf_line_endings_survive_a_link(run: Run, decoder: Fake) -> None:
    """Copilot round 1 on PR 28 (row 69): only the Clip value changes, CRLF included."""
    r0 = setup_files(run)
    path = review_path(run, r0)
    crlf = path.read_text(encoding="utf-8").replace("\n", "\r\n")
    path.write_bytes(crlf.encode("utf-8"))
    clips.execute_clips(run.settings, run.run_id)
    links = {sid: review.clip_link(sid) for sid in (f"{r0}:0:0", f"{r0}:2:0", f"{r0}:3:0")}
    assert path.read_bytes() == review.set_clips(crlf, r0, links).encode("utf-8")
    assert b"\r\n" in path.read_bytes() and b"\n" not in path.read_bytes().replace(b"\r\n", b"")


# ---- Task 6.6: clips/index.json (Copilot round 2 on PR 28; rows 70 and 71)


def index_path(run: Run) -> Path:
    return run.dir / "clips" / clips.INDEX_FILE


def read_index(run: Run) -> dict[str, Any]:
    return json.loads(index_path(run).read_text(encoding="utf-8"))


def records_by_id(run: Run) -> dict[str, dict[str, Any]]:
    lines = (run.dir / evaluate.SPANS_FILE).read_text(encoding="utf-8").splitlines()
    return {r["id"]: r for r in map(json.loads, lines)}


def selected_names(r0: str) -> list[str]:
    return [review.clip_name(f"{r0}:{seg}:0") for seg in (0, 2, 3)]


def test_index_records_what_each_clip_was_cut_from(run: Run, decoder: Fake) -> None:
    r0 = setup_files(run)
    clips.execute_clips(run.settings, run.run_id)
    doc = read_index(run)
    assert doc["schema_version"] == 1 and sorted(doc["clips"]) == sorted(selected_names(r0))
    sha = next(r["audio_sha256"] for r in json.loads((run.dir / paths.SAMPLE_FILE).read_text())["recordings"])
    records = records_by_id(run)
    for seg, first, last in ((0, 0.0, 4.5), (2, 6.5, 11.5), (3, 1.0, 6.0)):
        sid = f"{r0}:{seg}:0"
        assert doc["clips"][review.clip_name(sid)] == {
            "span_fingerprint": review.span_fingerprint(records[sid]),
            "first": first,
            "last": last,  # before the clamp to the audio's end (10 s)
            "audio_sha256": sha,
        }
    assert SENTINEL not in index_path(run).read_text(encoding="utf-8")


@pytest.mark.parametrize("change", ["text", "start", "end", "context"])
def test_a_changed_span_gets_its_clip_cut_again(run: Run, decoder: Fake, change: str) -> None:
    r0 = setup_files(run)
    forget_inputs(run)
    clips.execute_clips(run.settings, run.run_id)
    target = run.dir / "clips" / review.clip_name(f"{r0}:0:0")
    before = target.read_bytes()
    records = list(records_by_id(run).values())
    value = {"text": {"x": "other"}, "start": 2.4, "end": 3.5, "context": {}}[change]
    next(r for r in records if r["id"] == f"{r0}:0:0")["texts" if change == "text" else change] = value
    write_spans(run, records)
    decoder.calls.clear()
    result = clips.execute_clips(run.settings, run.run_id)
    assert (result.written, result.existing, result.links_added) == (1, 2, 0)
    assert decoder.calls == [f"{r0}.mp3"]
    entry = read_index(run)["clips"][target.name]
    assert entry["span_fingerprint"] == review.span_fingerprint(records_by_id(run)[f"{r0}:0:0"])
    if change in ("start", "end"):
        assert target.read_bytes() != before and (entry["first"], entry["last"]) != (0.0, 4.5)
    assert clips.execute_clips(run.settings, run.run_id).written == 0  # the new entry matches


def test_a_new_padding_cuts_every_clip_again(run: Run, decoder: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_files(run)
    clips.execute_clips(run.settings, run.run_id)
    monkeypatch.setattr(clips, "PAD_S", 1.0)
    assert clips.execute_clips(run.settings, run.run_id).written == 3


@pytest.mark.parametrize("legacy", ["no_index", "no_entry", "no_clip_file"])
def test_a_clip_without_a_matching_entry_is_cut_again(run: Run, decoder: Fake, legacy: str) -> None:
    """Run 01a20aec's 84 clips have no index: each is cut again when `clips` next selects it (row 71)."""
    r0 = setup_files(run)
    clips.execute_clips(run.settings, run.run_id)
    name = review.clip_name(f"{r0}:2:0")
    if legacy == "no_index":
        index_path(run).unlink()
    elif legacy == "no_entry":
        doc = read_index(run)
        del doc["clips"][name]
        index_path(run).write_text(json.dumps(doc), encoding="utf-8")
    else:
        (run.dir / "clips" / name).unlink()
    result = clips.execute_clips(run.settings, run.run_id)
    assert (result.written, result.existing) == ((3, 0) if legacy == "no_index" else (1, 2))
    assert sorted(read_index(run)["clips"]) == sorted(selected_names(r0))
    assert (run.dir / "clips" / name).is_file()


INDEX_DAMAGES = {
    # the whole index: every selected clip is cut again
    "not_json": (lambda doc: "{not json", 3),
    "list": (lambda doc: [doc], 3),
    "null": (lambda doc: None, 3),
    "version_missing": (lambda doc: {"clips": doc["clips"]}, 3),
    "version_bool": (lambda doc: {**doc, "schema_version": True}, 3),
    "version_string": (lambda doc: {**doc, "schema_version": "1"}, 3),
    "version_2": (lambda doc: {**doc, "schema_version": 2}, 3),
    "clips_missing": (lambda doc: {"schema_version": 1}, 3),
    "clips_null": (lambda doc: {**doc, "clips": None}, 3),
    "clips_list": (lambda doc: {**doc, "clips": list(doc["clips"])}, 3),
    # one entry: only that clip is cut again
    "entry_null": (lambda doc: _entry(doc, None), 1),
    "entry_list": (lambda doc: _entry(doc, []), 1),
    "fingerprint_missing": (lambda doc: _field(doc, "span_fingerprint", ...), 1),
    "first_missing": (lambda doc: _field(doc, "first", ...), 1),
    "last_missing": (lambda doc: _field(doc, "last", ...), 1),
    "sha_missing": (lambda doc: _field(doc, "audio_sha256", ...), 1),
    "fingerprint_number": (lambda doc: _field(doc, "span_fingerprint", 7), 1),
    "fingerprint_other": (lambda doc: _field(doc, "span_fingerprint", "0" * 64), 1),
    "sha_null": (lambda doc: _field(doc, "audio_sha256", None), 1),
    "sha_other": (lambda doc: _field(doc, "audio_sha256", "0" * 64), 1),
    "first_string": (lambda doc: _field(doc, "first", "6.5"), 1),
    "first_other": (lambda doc: _field(doc, "first", 6.0), 1),
    "last_null": (lambda doc: _field(doc, "last", None), 1),
    "last_nan": (lambda doc: _field(doc, "last", float("nan")), 1),
    "last_inf": (lambda doc: _field(doc, "last", float("inf")), 1),
    "first_minus_inf": (lambda doc: _field(doc, "first", float("-inf")), 1),
}
DAMAGED = "_2_0.wav"  # the clip of span `<r0>:2:0`: first 6.5, last 11.5


def _entry(doc: dict[str, Any], value: Any) -> dict[str, Any]:
    name = next(n for n in doc["clips"] if n.endswith(DAMAGED))
    doc["clips"][name] = value
    return doc


def _field(doc: dict[str, Any], field: str, value: Any) -> dict[str, Any]:
    entry = next(e for n, e in doc["clips"].items() if n.endswith(DAMAGED))
    if value is ...:
        del entry[field]
    else:
        entry[field] = value
    return doc


def test_bool_bounds_do_not_match(run: Run, decoder: Fake) -> None:
    """A bool is not a number, though `True == 1` (lens 11): a `first` of 1.0 stored as `true` is no match."""
    r0 = setup_files(run)
    forget_inputs(run)
    records = list(records_by_id(run).values())
    next(r for r in records if r["id"] == f"{r0}:3:0")["start"] = 3.0  # first = 1.0
    write_spans(run, records)
    clips.execute_clips(run.settings, run.run_id)
    doc = read_index(run)
    doc["clips"][review.clip_name(f"{r0}:3:0")]["first"] = True
    index_path(run).write_text(json.dumps(doc), encoding="utf-8")
    assert clips.execute_clips(run.settings, run.run_id).written == 1


@pytest.mark.parametrize("damage", list(INDEX_DAMAGES))
def test_unusable_index_or_entry_cuts_again(run: Run, decoder: Fake, damage: str) -> None:
    """Lens 11 for the `clips/index.json` reader: no shape crashes; an unusable index or entry means no match."""
    r0 = setup_files(run)
    clips.execute_clips(run.settings, run.run_id)
    change, expected_writes = INDEX_DAMAGES[damage]
    doc = change(read_index(run))
    index_path(run).write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    result = clips.execute_clips(run.settings, run.run_id)
    assert (result.written, result.existing) == (expected_writes, 3 - expected_writes)
    fresh = read_index(run)
    assert fresh["schema_version"] == 1 and sorted(fresh["clips"]) == sorted(selected_names(r0))
    assert clips.execute_clips(run.settings, run.run_id).written == 0


def test_entries_and_clips_of_unselected_spans_are_never_touched(run: Run, decoder: Fake) -> None:
    r0 = setup_files(run)
    clips.execute_clips(run.settings, run.run_id)
    other = run.dir / "clips" / review.clip_name(f"{r0}:1:0")  # the high-confidence span: not selected
    other.write_bytes(b"not a clip")
    doc = read_index(run)
    doc["clips"][other.name] = {"anything": [1]}
    doc["clips"]["stray.wav"] = None
    del doc["clips"][review.clip_name(f"{r0}:0:0")]  # forces a re-cut, so the index is rewritten
    index_path(run).write_text(json.dumps(doc), encoding="utf-8")
    assert clips.execute_clips(run.settings, run.run_id).written == 1
    fresh = read_index(run)["clips"]
    assert fresh[other.name] == {"anything": [1]} and fresh["stray.wav"] is None
    assert other.read_bytes() == b"not a clip"


def test_a_span_moved_past_the_audio_end_loses_its_stale_clip(run: Run, decoder: Fake) -> None:
    r0 = setup_files(run)
    forget_inputs(run)
    clips.execute_clips(run.settings, run.run_id)
    path = review_path(run, r0)
    assert {i.span_id: i.clip for i in review.parse_review_file(path).items}[f"{r0}:2:0"] == review.clip_link(
        f"{r0}:2:0"
    )
    name = review.clip_name(f"{r0}:2:0")
    records = list(records_by_id(run).values())
    moved = next(r for r in records if r["id"] == f"{r0}:2:0")
    moved["start"], moved["end"] = SECONDS + 1.0, SECONDS + 2.0
    write_spans(run, records)
    result = clips.execute_clips(run.settings, run.run_id)
    assert (result.written, result.existing, result.out_of_range, result.links_added) == (0, 2, 1, 0)
    assert not (run.dir / "clips" / name).exists() and name not in read_index(run)["clips"]
    items = {i.span_id: i for i in review.parse_review_file(path).items}
    assert items[f"{r0}:2:0"].clip is None  # its own link is cleared with the stale clip
    assert items[f"{r0}:0:0"].clip == review.clip_link(f"{r0}:0:0") and "**Clip:**\n" in path.read_text()


def test_a_stale_clip_is_not_linked_before_it_is_cut_again(run: Run, decoder: Fake) -> None:
    """A regenerated review file (blank Clip) next to a stale clip: the link is written only for the new cut."""
    r0 = setup_files(run)
    clips.execute_clips(run.settings, run.run_id)
    index_path(run).unlink()
    decoder.fail = RuntimeError("boom")
    path = review_path(run, r0)
    path.write_text(path.read_text(encoding="utf-8").replace(review.clip_link(f"{r0}:0:0"), "", 1), encoding="utf-8")
    with pytest.raises(CompareError):
        clips.execute_clips(run.settings, run.run_id)
    assert review.parse_review_file(path).items[0].clip is None


@pytest.mark.parametrize("bound", ["NaN", "Infinity", "-Infinity", '"1.0"', "true", "null", "1" + "0" * 400, "1e308"])
def test_unusable_span_bound_refused_before_any_write(run: Run, decoder: Fake, bound: str) -> None:
    """Lens 11 for the bounds `clips` reads: a selected span's start must be a finite number, not a bool or string."""
    r0 = setup_files(run)
    forget_inputs(run)
    path = run.dir / evaluate.SPANS_FILE
    lines = path.read_text(encoding="utf-8").splitlines()
    lines = [
        line.replace('"start": 1.0,', f'"start": {bound},', 1) if f'"{r0}:0:0"' in line else line for line in lines
    ]
    assert any(f'"start": {bound},' in line for line in lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    before = snapshot(run)
    with pytest.raises(CompareError) as err:
        clips.execute_clips(run.settings, run.run_id)
    assert err.value.code == SPANS_MISSING and decoder.calls == [] and snapshot(run) == before


@pytest.mark.parametrize("change", ["text", "start", "added", "removed"])
def test_a_review_file_whose_spans_changed_is_refused(run: Run, decoder: Fake, change: str) -> None:
    """Code review on task 6.6: a new clip must not sit under a section's old text and range (row 71)."""
    r0 = setup_files(run)
    records = list(records_by_id(run).values())
    target = next(r for r in records if r["id"] == f"{r0}:1:0")  # not even a selected span: the file is stale
    if change == "text":
        target["texts"] = {"x": SENTINEL + "2"}
    elif change == "start":
        target["start"] = 5.5
    elif change == "added":
        records.append(span(r0, 7, 7.0, 7.5, "minor"))
    else:
        records.remove(target)
    write_spans(run, records)
    before = snapshot(run)
    with pytest.raises(CompareError) as err:
        clips.execute_clips(run.settings, run.run_id)
    assert err.value.code == KEY_INVALID and f"recording {r0}: span " in str(err.value)
    assert SENTINEL not in str(err.value) and decoder.calls == [] and snapshot(run) == before
    out = cli(run)
    assert out.exit_code == 2 and "review-files --force" in out.output


@pytest.mark.parametrize("damage", ["schema_3", "inputs_null"])
def test_an_unusable_key_is_refused(run: Run, decoder: Fake, damage: str) -> None:
    setup_files(run)
    path = run.dir / "key.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc.update({"schema_3": {"schema_version": 3}, "inputs_null": {"inputs": None}}[damage])
    path.write_text(json.dumps(doc), encoding="utf-8")
    before = snapshot(run)
    with pytest.raises(CompareError) as err:
        clips.execute_clips(run.settings, run.run_id)
    assert err.value.code == KEY_INVALID and snapshot(run) == before


@pytest.mark.parametrize("damage", ["missing", "not_json", "schema_1"])
def test_no_fingerprints_to_check_cuts_as_before(run: Run, decoder: Fake, damage: str) -> None:
    """A missing or unreadable key, or a schema-1 one (run 01a20aec), leaves only the index check."""
    setup_files(run)
    path = run.dir / "key.json"
    if damage == "missing":
        path.unlink()
    elif damage == "not_json":
        path.write_text("{not json", encoding="utf-8")
    else:
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["schema_version"] = 1
        del doc["inputs"]
        path.write_text(json.dumps(doc), encoding="utf-8")
    assert clips.execute_clips(run.settings, run.run_id).written == 3


def test_an_unusable_spans_file_refuses_the_input_check(run: Run, decoder: Fake) -> None:
    setup_files(run)
    (run.dir / evaluate.SPANS_FILE).write_text('{"id": "x"}\n', encoding="utf-8")  # no class
    with pytest.raises(CompareError) as err:
        clips.execute_clips(run.settings, run.run_id)
    assert err.value.code == "spans_missing" and not (run.dir / "clips").exists()
