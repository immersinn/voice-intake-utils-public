# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare metrics` (task 4.4): loading a run, excluding partial recordings, and the two output files.

Hand-written hypotheses in tmp dirs. Every text carries the sentinel word `zebracorn`, which must reach `spans.jsonl`
(it holds text by design, D6) and never `metrics.json` or a message (ADR-0016).
"""

import json
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from voiceintake.cli import app
from voiceintake.compare import evaluate, paths, registry
from voiceintake.compare import manifest as mf
from voiceintake.compare.errors import (
    MANIFEST_INVALID,
    NO_COMPLETE_RECORDINGS,
    RUN_NOT_FOUND,
    RUN_NOT_STARTED,
    SAMPLE_INVALID,
    CompareError,
)
from voiceintake.compare.sample import SCHEMA_VERSION, write_sample
from voiceintake.config import Settings

SENTINEL = "zebracorn"
BASE = registry.BASELINE_KEY
CANDIDATES = [e.key for e in registry.CANDIDATES]
WHISPER = "whisper-large-v3"
runner = CliRunner()


def seg(start: float, end: float, text: str, **extra: Any) -> dict[str, Any]:
    return {"start": start, "end": end, "text": text, "words": [], "avg_logprob": None, "no_speech_prob": None, **extra}


def hyp(key: str) -> dict[str, Any]:
    """Two segments: the first differs in one content word for Whisper, the second agrees everywhere."""
    first = f"push the {SENTINEL} branch to postgres" if key != WHISPER else "push the zebra corn branch to postgres"
    confidence = {"avg_logprob": -0.2, "no_speech_prob": 0.1} if key == WHISPER else {}
    return {"segments": [seg(0.0, 2.0, first, **confidence), seg(2.0, 4.0, f"then {SENTINEL} is done", **confidence)]}


class Run:
    def __init__(self, tmp: Path, count: int = 3) -> None:
        raw = tmp / "raw-data"
        self.settings = Settings(
            RAW_DATA_DIR=str(raw),
            TRANSCRIPTS_DIR=str(tmp / "transcriptions"),
            _env_file=None,  # pyright: ignore[reportCallIssue]
        )
        self.root = paths.comparisons_root(raw)
        self.root.mkdir(parents=True)
        self.ids = [str(uuid.UUID(int=i + 1)) for i in range(count)]
        self.run_id = str(uuid.uuid7())
        sample = {
            "schema_version": SCHEMA_VERSION,
            "run_id": self.run_id,
            "created_at": "2026-11-26T10:00:00+00:00",
            "baseline": {"model_name": "nvidia/parakeet-tdt-0.6b-v3", "model_version": "v", "engine": "parakeet"},
            "limit": 20,
            "explicit_recordings": False,
            "seed": 7,
            "groups": {g: {"qualifying": 1, "sampled": 1} for g in ("reviewed", "other", "discarded")},
            "qualifying": count,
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
                for i, rid in enumerate(self.ids)
            ],
        }
        write_sample(self.root, uuid.UUID(self.run_id), sample)
        self.dir = self.root / self.run_id
        pair = {"status": mf.DONE, "processing_s": 2.0, "audio_s": 4.0, "rtf": 0.5, "peak_rss_mb": 100.0}
        self.manifest: dict[str, Any] = {
            "schema_version": 1,
            "run_id": self.run_id,
            "models": [{"key": e.key, "family": e.family} for e in registry.CANDIDATES],
            "pairs": {k: {rid: {**pair, "truncated_cuts": []} for rid in self.ids} for k in CANDIDATES},
        }
        self.save()
        for key in [BASE, *CANDIDATES]:
            for rid in self.ids:
                self.write_hyp(key, rid, hyp(key))

    def save(self) -> None:
        mf.write_json_atomic(self.dir / paths.MANIFEST_FILE, self.manifest)

    def write_hyp(self, key: str, rid: str, data: Any) -> None:
        path = paths.hyp_path(self.root, self.run_id, key, rid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def metrics(self) -> dict[str, Any]:
        return json.loads((self.dir / evaluate.METRICS_FILE).read_text(encoding="utf-8"))

    def spans(self) -> list[dict[str, Any]]:
        lines = (self.dir / evaluate.SPANS_FILE).read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def outputs(self) -> list[Path]:
        return [p for p in (self.dir / evaluate.METRICS_FILE, self.dir / evaluate.SPANS_FILE) if p.exists()]


@pytest.fixture
def run(tmp_path: Path) -> Run:
    return Run(tmp_path)


def test_metrics_writes_both_files_with_every_metric(run: Run) -> None:
    result = evaluate.execute_metrics(run.settings, run.run_id)
    doc = run.metrics()
    assert result.included == run.ids and result.excluded == []
    assert doc["models"] == [BASE, *CANDIDATES]
    assert doc["families"][BASE] == registry.FAMILY_PARAKEET
    assert doc["recordings_included"] == run.ids and doc["recordings_excluded"] == []
    overall = doc["overall"]
    for name in ("words", "pairwise_wer", "unanimity", "loo_majority", "quantization", "spans", "pathology"):
        assert name in overall
    assert set(overall["confidence"]) == {WHISPER}  # only Whisper reports confidences
    assert set(doc["runtime"]) == set(CANDIDATES)
    assert set(doc["per_recording"]) == set(run.ids)
    assert "adjudicated" not in json.dumps(doc)  # adjudicated metrics are absent, not zero
    assert doc["thresholds"]["merge_gap"] == 2


def test_spans_carry_text_class_and_contested_models(run: Run) -> None:
    result = evaluate.execute_metrics(run.settings, run.run_id)
    spans = run.spans()
    assert len(spans) == result.span_total == len(run.ids)  # one span per recording, in its first segment
    first = spans[0]
    assert first["id"] == f"{run.ids[0]}:0:0"
    assert first["class"] == "material"
    assert "domain_term" not in first["tags"]
    assert SENTINEL in first["texts"][BASE]  # spans.jsonl holds text by design (D6)
    assert isinstance(first["contested_for"], list)
    assert result.spans_by_class["material"] == len(run.ids)


def test_metrics_json_and_the_summary_hold_no_transcript_text(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evaluate, "get_settings", lambda: run.settings)
    out = runner.invoke(app, ["compare", "metrics", run.run_id])
    assert out.exit_code == 0, out.output
    assert f"metrics {run.run_id}: 3 recordings (0 excluded), 3 spans" in out.output
    text = (run.dir / evaluate.METRICS_FILE).read_text(encoding="utf-8")
    for word in (SENTINEL, "zebra", "postgres", "branch", "push"):
        assert word not in text
        assert word not in out.output


def test_a_partial_run_excludes_and_lists_the_incomplete_recordings(run: Run) -> None:
    run.manifest["pairs"][WHISPER][run.ids[1]]["status"] = mf.FAILED
    run.save()
    run.write_hyp(BASE, run.ids[2], {"segments": "not a list"})
    result = evaluate.execute_metrics(run.settings, run.run_id)
    doc = run.metrics()
    assert result.included == doc["recordings_included"] == [run.ids[0]]
    assert doc["recordings_excluded"] == [
        {"recording_id": run.ids[1], "reason": evaluate.EXCLUDED_PAIRS_NOT_DONE, "models": [WHISPER]},
        {"recording_id": run.ids[2], "reason": evaluate.EXCLUDED_HYP_UNREADABLE, "models": [BASE]},
    ]
    assert set(doc["per_recording"]) == {run.ids[0]}
    assert doc["runtime"][WHISPER]["rtf"] == 0.5


def test_a_recording_whose_segments_differ_is_excluded(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    shorter = hyp(WHISPER)
    shorter["segments"] = shorter["segments"][:1]
    run.write_hyp(WHISPER, run.ids[0], shorter)
    monkeypatch.setattr(evaluate, "get_settings", lambda: run.settings)
    out = runner.invoke(app, ["compare", "metrics", run.run_id])
    assert out.exit_code == 0
    assert f"excluded {run.ids[0]}: {evaluate.EXCLUDED_SEGMENTS_DIFFER}" in out.output
    assert run.metrics()["recordings_included"] == run.ids[1:]


@pytest.mark.parametrize(
    ("key", "bad_segment", "models"),
    [
        (BASE, "a string, not a segment", [BASE]),
        (BASE, {"end": 2.0, "text": "no start"}, [BASE]),
        (WHISPER, {"start": "0", "end": 2.0, "text": "x"}, [WHISPER]),  # a bound that is not a number (Copilot, PR 25)
        (WHISPER, {"start": 0.0, "end": float("inf"), "text": "x"}, [WHISPER]),  # infinite bound (Copilot round 3)
        (BASE, {"start": float("nan"), "end": 2.0, "text": "x"}, [BASE]),  # NaN bound
        (WHISPER, seg(0.0, 2.0, "push it", words=[{"start": 0.0, "end": float("inf"), "text": "push"}]), []),
        (BASE, {"start": 0.0, "end": 2.0, "text": "x", "avg_logprob": "not a number"}, []),
        # a word timestamp that is not a number fails inside alignment, not in span building (Copilot, PR 25)
        (WHISPER, seg(0.0, 2.0, "push it", words=[{"start": "bad", "end": 1.0, "text": "push"}]), []),
    ],
)
def test_a_malformed_segment_excludes_its_recording_and_the_rest_still_runs(
    run: Run, key: str, bad_segment: Any, models: list[str]
) -> None:
    broken = hyp(key)
    broken["segments"][0] = bad_segment
    run.write_hyp(key, run.ids[0], broken)
    result = evaluate.execute_metrics(run.settings, run.run_id)
    assert result.included == run.ids[1:]
    assert result.excluded == [
        {"recording_id": run.ids[0], "reason": evaluate.EXCLUDED_HYP_UNREADABLE, "models": models}
    ]


def test_a_candidate_cut_at_other_bounds_is_excluded(run: Run) -> None:
    """Same segment count, shifted bounds: aligning it would compare unrelated audio (Copilot, PR 25)."""
    shifted = hyp(WHISPER)
    shifted["segments"][1] = {**shifted["segments"][1], "start": 2.5}
    run.write_hyp(WHISPER, run.ids[0], shifted)
    result = evaluate.execute_metrics(run.settings, run.run_id)
    assert result.included == run.ids[1:]
    assert result.excluded == [
        {"recording_id": run.ids[0], "reason": evaluate.EXCLUDED_SEGMENTS_DIFFER, "models": [WHISPER]}
    ]


def test_same_input_gives_byte_identical_spans(run: Run) -> None:
    evaluate.execute_metrics(run.settings, run.run_id)
    first = (run.dir / evaluate.SPANS_FILE).read_bytes()
    before = {k: v for k, v in run.metrics().items() if k != "computed_at"}
    evaluate.execute_metrics(run.settings, run.run_id)
    assert (run.dir / evaluate.SPANS_FILE).read_bytes() == first
    assert {k: v for k, v in run.metrics().items() if k != "computed_at"} == before


def refused(run: Run, code: str, run_id: str | None = None) -> None:
    with pytest.raises(CompareError) as info:
        evaluate.execute_metrics(run.settings, run.run_id if run_id is None else run_id)
    assert info.value.code == code
    assert SENTINEL not in str(info.value)
    assert run.outputs() == []


def test_refusals_write_nothing(run: Run) -> None:
    refused(run, RUN_NOT_FOUND, "../elsewhere")
    refused(run, RUN_NOT_FOUND, str(uuid.uuid7()))
    for rid in run.ids:
        run.manifest["pairs"][WHISPER][rid]["status"] = mf.PENDING
    run.save()
    refused(run, NO_COMPLETE_RECORDINGS)
    run.manifest = {"schema_version": 1, "models": [], "pairs": {}}
    run.save()
    refused(run, RUN_NOT_STARTED)
    (run.dir / paths.MANIFEST_FILE).write_text("{not json", encoding="utf-8")
    refused(run, RUN_NOT_STARTED)
    (run.dir / paths.MANIFEST_FILE).unlink()
    refused(run, RUN_NOT_STARTED)


@pytest.mark.parametrize("key", ["../other-run", ".", "..", "", "a\x00b"])
def test_a_model_key_that_is_not_a_folder_name_is_refused_by_metrics(
    run: Run, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    run.manifest["models"].append({"key": key, "family": "f"})
    run.manifest["pairs"][key] = dict.fromkeys(run.ids, {"status": mf.DONE})
    run.save()
    refused(run, MANIFEST_INVALID)  # before any hyp/ read, nothing written
    monkeypatch.setattr(evaluate, "get_settings", lambda: run.settings)
    out = runner.invoke(app, ["compare", "metrics", run.run_id])
    assert out.exit_code == 2
    assert MANIFEST_INVALID in out.output
    assert run.outputs() == []


def test_a_run_json_from_another_run_is_refused(run: Run) -> None:
    """Copilot round 4 on PR 25: a copied run.json would mix in another run's statuses and timings."""
    run.manifest["run_id"] = str(uuid.uuid7())
    run.save()
    refused(run, MANIFEST_INVALID)


def test_a_sample_naming_another_run_or_malformed_is_refused(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    sample_path = run.dir / paths.SAMPLE_FILE
    data = json.loads(sample_path.read_text(encoding="utf-8"))
    sample_path.write_text(json.dumps({**data, "run_id": str(uuid.uuid7())}), encoding="utf-8")
    refused(run, SAMPLE_INVALID)
    sample_path.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(evaluate, "get_settings", lambda: run.settings)
    out = runner.invoke(app, ["compare", "metrics", run.run_id])
    assert out.exit_code == 2
    assert SAMPLE_INVALID in out.output


def test_a_run_folder_linked_outside_the_comparisons_root_is_refused(
    run: Run, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "copy"
    run.dir.rename(outside)
    run.dir.symlink_to(outside, target_is_directory=True)
    refused(run, RUN_NOT_FOUND)
    assert not (outside / evaluate.METRICS_FILE).exists() and not (outside / evaluate.SPANS_FILE).exists()


def test_a_run_folder_link_that_stays_a_direct_child_of_the_root_is_accepted(run: Run) -> None:
    alias = run.root / "alias"
    alias.symlink_to(run.dir, target_is_directory=True)
    assert paths.checked_run_dir(run.root, "alias") == alias
    assert paths.checked_run_dir(run.root, "a\x00b") is None


def test_a_model_folder_linked_to_another_runs_hyp_is_not_read(run: Run) -> None:
    other = run.root / str(uuid.uuid7()) / paths.HYP_DIRNAME
    other.mkdir(parents=True)
    key = CANDIDATES[0]
    folder = run.dir / paths.HYP_DIRNAME / key
    shutil.copytree(folder, other / key)  # same segment bounds, so only the containment check can exclude it
    shutil.rmtree(folder)
    folder.symlink_to(other / key, target_is_directory=True)
    refused(run, NO_COMPLETE_RECORDINGS)  # every recording of the run lost that model's hypothesis


def test_a_model_folder_linked_to_a_sibling_model_is_not_read(run: Run) -> None:
    first, second = CANDIDATES[0], CANDIDATES[1]
    folder = run.dir / paths.HYP_DIRNAME / first
    shutil.rmtree(folder)
    folder.symlink_to(run.dir / paths.HYP_DIRNAME / second, target_is_directory=True)  # another model's transcripts
    assert paths.checked_hyp_path(run.dir, first, run.ids[0]) is None
    assert not paths.hyp_dirs_inside(run.dir, [first])
    refused(run, NO_COMPLETE_RECORDINGS)


def test_a_hyp_folder_linked_to_another_runs_hyp_is_not_read(run: Run) -> None:
    other = run.root / str(uuid.uuid7()) / paths.HYP_DIRNAME
    other.parent.mkdir()
    hyp = run.dir / paths.HYP_DIRNAME
    shutil.copytree(hyp, other)  # same files, so only the containment check can exclude them
    shutil.rmtree(hyp)
    hyp.symlink_to(other, target_is_directory=True)
    assert paths.checked_hyp_path(run.dir, CANDIDATES[0], run.ids[0]) is None
    refused(run, NO_COMPLETE_RECORDINGS)


def test_a_link_inside_the_models_own_hyp_folder_is_read(run: Run) -> None:
    key = CANDIDATES[0]
    folder = run.dir / paths.HYP_DIRNAME / key
    target = folder / f"{run.ids[0]}.json"
    real = folder / "real.json"
    target.rename(real)
    target.symlink_to(real)
    assert paths.checked_hyp_path(run.dir, key, run.ids[0]) == real


def test_a_hypothesis_path_with_a_nul_byte_is_not_read(run: Run) -> None:
    assert paths.checked_hyp_path(run.dir, "a\x00b", run.ids[0]) is None
    assert paths.hyp_dirs_inside(run.dir, ["a\x00b"]) is False
