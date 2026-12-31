# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare run` (task 3.6): preconditions, the manifest, the VAD re-run, failures and resume.

Unit tests with `FakeCutEngine`, a scripted VAD and synthetic audio in tmp dirs. The transcripts and the fake outputs
carry a sentinel word that must never reach `run.json` or a message (ADR-0016).
"""

import hashlib
import json
import math
import struct
import uuid
import wave
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pytest
import typer
from typer.testing import CliRunner

from voiceintake.compare import fetch, paths, registry
from voiceintake.compare import run as run_mod
from voiceintake.compare.engines.base import Cut, CutEngine, CutResult, FakeCutEngine
from voiceintake.compare.errors import (
    AUDIO_CHANGED,
    CUT_TOO_LONG,
    DECODE_ERROR,
    ENGINE_ERROR,
    MODEL_NOT_CACHED,
    NO_BASELINE,
    RUN_ALREADY_STARTED,
    RUN_NOT_FOUND,
    RUN_PARAMS_CHANGED,
    SAMPLE_INVALID,
    UNKNOWN_MODEL,
    CompareError,
)
from voiceintake.compare.registry import ModelEntry
from voiceintake.compare.run import RunDeps, execute_run, run_command
from voiceintake.compare.sample import SCHEMA_VERSION, baseline_identity, write_sample
from voiceintake.config import Settings
from voiceintake.stt.engine import Word
from voiceintake.stt.parakeet import AudioChunk

SENTINEL = "zebracadabra"
SR = 16000
NAME, VERSION = baseline_identity()
DEFAULT_SEGMENTS = [(0.0, 1.0), (1.5, 2.5)]


class Interrupt(BaseException):  # noqa: N818 -- stands for a kill: not an Exception, so nothing swallows it
    pass


def entry(key: str, *, revision: str = "a" * 40, max_cut_s: float = 30.0, decoding: Mapping[str, object] | None = None):
    return ModelEntry(
        key=key,
        family="fam",
        repo=f"org/{key}",
        revision=revision,
        licence="MIT",
        library="sherpa-onnx",
        packages=("pkg",),
        decoding=MappingProxyType(dict(decoding or {"beam_size": 5})),
        max_cut_s=max_cut_s,
    )


class ScriptedVad:
    def __init__(self, spans: Sequence[tuple[float, float]] = (), error: type[Exception] | None = None) -> None:
        self.spans = list(spans)
        self.error = error
        self.calls = 0

    def split(self, samples: np.ndarray) -> list[AudioChunk]:
        self.calls += 1
        if self.error is not None:
            raise self.error(f"{SENTINEL} vad")
        return [AudioChunk(round(s * SR), samples[round(s * SR) : round((s + n) * SR)]) for s, n in self.spans]


class Engine(FakeCutEngine):
    """A `FakeCutEngine` that can also raise a kill (`interrupt_on`, the 1-based call) or return a wrong count."""

    def __init__(self, key: str, interrupt_on: int | None = None, drop_one: bool = False, **kw: Any) -> None:
        super().__init__(key, **kw)
        self.interrupt_on = interrupt_on
        self.drop_one = drop_one

    def transcribe_cuts(self, audio: np.ndarray, cuts: Sequence[Cut]) -> list[CutResult]:
        if self.interrupt_on == self.calls + 1:
            self.calls += 1
            raise Interrupt
        results = super().transcribe_cuts(audio, cuts)
        return results[1:] if self.drop_one else results


def write_wav(path: Path, seconds: float, hz: float) -> None:
    n = round(seconds * SR)
    frames = b"".join(struct.pack("<h", round(9000 * math.sin(2 * math.pi * hz * i / SR))) for i in range(n))
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SR)
        handle.writeframes(frames)


class World:
    """A settings object over tmp dirs, a sample of `count` recordings and their baseline transcripts."""

    def __init__(
        self,
        tmp: Path,
        count: int = 3,
        segments: Sequence[tuple[float, float]] = DEFAULT_SEGMENTS,
        seconds: float = 3.0,
        chunk_max_s: int = 30,
    ) -> None:
        self.raw, self.transcripts = tmp / "raw-data", tmp / "transcriptions"
        self.settings = Settings(
            RAW_DATA_DIR=str(self.raw),
            TRANSCRIPTS_DIR=str(self.transcripts),
            STT_CHUNK_MAX_S=chunk_max_s,
            COMPARE_THREADS=2,
            _env_file=None,  # pyright: ignore[reportCallIssue]
        )
        self.root = paths.comparisons_root(self.raw)
        for directory in (self.raw, self.transcripts, self.root):
            directory.mkdir(parents=True)
        self.cache = tmp / "cache"
        self.ids = [str(uuid.UUID(int=i + 1)) for i in range(count)]
        recordings = []
        for i, rid in enumerate(self.ids):
            audio = self.raw / f"{rid}.wav"
            write_wav(audio, seconds, 300 + 40 * i)
            self.write_baseline(rid, segments)
            recordings.append(
                {
                    "recording_id": rid,
                    "audio_file": audio.name,
                    "audio_sha256": hashlib.sha256(audio.read_bytes()).hexdigest(),
                    "duration_s": seconds,
                    "original_name": f"REC{i}.wav",
                    "group": "other",
                }
            )
        self.sample = {
            "schema_version": SCHEMA_VERSION,
            "run_id": str(uuid.uuid7()),
            "created_at": "2026-11-23T10:00:00+00:00",
            "baseline": {"model_name": NAME, "model_version": VERSION, "engine": "parakeet"},
            "limit": 20,
            "explicit_recordings": False,
            "seed": 7,
            "groups": {g: {"qualifying": 1, "sampled": 1} for g in ("reviewed", "other", "discarded")},
            "qualifying": count + 4,
            "left_out_other_model": 2,
            "recordings": recordings,
        }
        write_sample(self.root, uuid.UUID(self.sample["run_id"]), self.sample)
        self.run_id: str = self.sample["run_id"]
        self.dir = self.root / self.run_id

    def write_baseline(self, rid: str, spans: Sequence[tuple[float, float]], **over: Any) -> None:
        payload = {
            "recording_id": rid,
            "engine": "parakeet",
            "model": NAME,
            "model_version": VERSION,
            "language": "en",
            "duration_s": 3.0,
            "segments": [
                {"start": s, "end": e, "text": f"{SENTINEL} base", "words": [{"start": s, "end": e, "text": SENTINEL}]}
                for s, e in spans
            ],
            **over,
        }
        (self.transcripts / f"{rid}.json").write_text(json.dumps(payload), encoding="utf-8")

    def hyp(self, key: str) -> Path:
        return self.dir / "hyp" / key

    def manifest(self) -> dict[str, Any]:
        return json.loads((self.dir / "run.json").read_text(encoding="utf-8"))

    def snapshot(self) -> dict[str, tuple[bytes, int]]:
        return {
            str(p.relative_to(self.root)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in sorted(self.root.rglob("*"))
            if p.is_file()
        }


class Harness:
    def __init__(self, world: World, entries: list[ModelEntry]) -> None:
        self.world = world
        self.entries = {e.key: e for e in entries}
        self.engines: dict[str, Callable[[], CutEngine]] = {e.key: lambda e=e: Engine(e.key) for e in entries}  # type: ignore[misc]
        self.loaded: list[tuple[str, int]] = []
        self.versions: dict[str, str | None] = {"pkg": "1.0"}
        self.vad = ScriptedVad()
        self.vad_file: Callable[[Path], Path] = lambda root: root / "silero_vad.onnx"
        self.made_vad = 0
        self.tick = 0.0
        self.make_vad_error: type[Exception] | None = None
        self.load_error: dict[str, Exception] = {}
        self.slept: list[float] = []

    def _load(self, library: str, key: str, model_dir: Path, threads: int, decoding: Mapping[str, object]) -> CutEngine:
        self.loaded.append((key, threads))
        if key in self.load_error:
            raise self.load_error[key]
        return self.engines[key]()

    def _make_vad(self, model: Path, chunk_max_s: float) -> ScriptedVad:
        self.made_vad += 1
        if self.make_vad_error is not None:
            raise self.make_vad_error(SENTINEL)
        return self.vad

    def _monotonic(self) -> float:
        self.tick += 1.0
        return self.tick

    def _select(self, keys: list[str] | None) -> list[ModelEntry]:
        if keys is None:
            return list(self.entries.values())
        missing = [k for k in keys if k not in self.entries]
        if missing:
            raise CompareError(UNKNOWN_MODEL, "unknown model")
        return [self.entries[k] for k in keys]

    def deps(self) -> RunDeps:
        return RunDeps(
            load_engine=self._load,
            make_vad=self._make_vad,
            model_dir=lambda e, root: root / e.key,
            vad_file=lambda root: self.vad_file(root),
            select=self._select,
            versions=lambda e: dict(self.versions),
            cache_root=lambda: self.world.cache,
            monotonic=self._monotonic,
            peak_rss_mb=lambda: 123.5,
            sherpa_version=lambda: "9.9.9",
            sleep=self.slept.append,
        )

    def run(self, keys: list[str] | None = None, resume: bool = False, cooldown_s: float = 0.0) -> int:
        return execute_run(self.world.settings, self.world.run_id, keys, resume, self.deps(), cooldown_s)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def harness(world: World) -> Harness:
    return Harness(world, [entry("m1"), entry("m2")])


# --- success, outputs and the manifest ---


def test_successful_run_exits_0_and_every_pair_is_done(world: World, harness: Harness) -> None:
    assert harness.run() == 0
    manifest = world.manifest()
    for key in ("m1", "m2"):
        for rid in world.ids:
            assert manifest["pairs"][key][rid]["status"] == "done"
            assert (world.hyp(key) / f"{rid}.json").is_file()
    assert manifest["ended_at"] is not None


def test_models_run_one_at_a_time_with_the_compare_threads(world: World, harness: Harness) -> None:
    harness.run()
    assert harness.loaded == [("m1", 2), ("m2", 2)]


def test_every_engine_is_closed_after_its_recordings(world: World) -> None:
    made: list[Engine] = []

    def make() -> Engine:
        made.append(Engine("m1"))
        return made[-1]

    harness = Harness(world, [entry("m1")])
    harness.engines["m1"] = make
    harness.run()
    assert [e.closed for e in made] == [True]


def test_candidate_output_has_exactly_the_baseline_segments_including_an_empty_one(world: World) -> None:
    harness = Harness(world, [entry("m1")])
    harness.engines["m1"] = lambda: Engine(
        "m1",
        respond=lambda cut: CutResult(
            text="" if cut.index == 1 else f"{SENTINEL} hyp",
            words=(Word(cut.start, cut.end, SENTINEL),) if cut.index == 0 else None,
            avg_logprob=-0.25 if cut.index == 0 else None,
        ),
    )
    harness.run()
    rid = world.ids[0]
    out = json.loads((world.hyp("m1") / f"{rid}.json").read_text(encoding="utf-8"))
    assert [(s["start"], s["end"]) for s in out["segments"]] == DEFAULT_SEGMENTS
    assert [s["text"] == "" for s in out["segments"]] == [False, True]
    assert out["segments"][0]["words"] == [{"start": 0.0, "end": 1.0, "text": SENTINEL}]
    assert out["segments"][1]["words"] == []
    assert [s["avg_logprob"] for s in out["segments"]] == [-0.25, None]
    assert [s["no_speech_prob"] for s in out["segments"]] == [None, None]
    assert (out["recording_id"], out["engine"], out["model"], out["model_version"]) == (
        rid,
        "sherpa-onnx",
        "org/m1",
        "a" * 40,
    )
    assert out["language"] is None  # the baseline's detected language is not carried over


def test_the_baseline_is_copied_into_hyp_in_the_candidate_schema(world: World, harness: Harness) -> None:
    harness.run()
    rid = world.ids[0]
    source = json.loads((world.transcripts / f"{rid}.json").read_text(encoding="utf-8"))
    copy = json.loads((world.hyp(registry.BASELINE_KEY) / f"{rid}.json").read_text(encoding="utf-8"))
    assert [(s["start"], s["end"], s["text"], s["words"]) for s in copy["segments"]] == [
        (s["start"], s["end"], s["text"], s["words"]) for s in source["segments"]
    ]
    assert all(s["avg_logprob"] is None and s["no_speech_prob"] is None for s in copy["segments"])
    assert (copy["engine"], copy["model"], copy["model_version"]) == ("parakeet", NAME, VERSION)


def test_the_baseline_is_read_from_transcriptions_never_from_superseded(world: World, harness: Harness) -> None:
    rid = world.ids[0]
    old = world.transcripts / "_superseded"
    old.mkdir()
    (old / f"{rid}.json").write_text(json.dumps({"segments": [{"start": 0, "end": 29, "text": "x"}]}), encoding="utf-8")
    harness.run()
    assert len(json.loads((world.hyp("m1") / f"{rid}.json").read_text(encoding="utf-8"))["segments"]) == 2


def test_manifest_records_the_spec_fields(world: World, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VI_GIT_COMMIT", "abc1234")
    harness.run()
    m = world.manifest()
    assert m["run_id"] == world.run_id
    assert uuid.UUID(m["run_id"]).version == 7
    assert m["started_at"] and m["ended_at"]
    assert m["git_commit"] == "abc1234"
    assert (m["stt_chunk_max_s"], m["sherpa_onnx_version"]) == (30, "9.9.9")
    assert m["sample"] == {
        "created_at": world.sample["created_at"],
        "limit": 20,
        "explicit_recordings": False,
        "seed": 7,
        "groups": {g: {"qualifying": 1, "sampled": 1} for g in ("reviewed", "other", "discarded")},
        "qualifying": 7,
        "left_out_other_model": 2,
    }
    assert m["baseline"]["key"] == registry.BASELINE_KEY
    assert (m["baseline"]["model_name"], m["baseline"]["model_version"]) == (NAME, VERSION)
    first = m["models"][0]
    assert first == {
        "key": "m1",
        "family": "fam",
        "repo": "org/m1",
        "revision": "a" * 40,
        "licence": "MIT",
        "library": "sherpa-onnx",
        "library_versions": {"pkg": "1.0"},
        "decoding": {"beam_size": 5},
        "max_cut_s": 30.0,
    }
    rec = m["recordings"][0]
    assert rec["recording_id"] == world.ids[0]
    assert rec["audio_sha256"] == world.sample["recordings"][0]["audio_sha256"]
    assert rec["duration_s"] == 3.0
    assert rec["baseline"] == {"engine": "parakeet", "model": NAME, "model_version": VERSION}
    pair = m["pairs"]["m1"][world.ids[0]]
    assert pair == {
        "status": "done",
        "error_code": None,
        "error_message": None,
        "processing_s": 1.0,
        "audio_s": 3.0,
        "rtf": pytest.approx(1 / 3),
        "peak_rss_mb": 123.5,
        "truncated_cuts": [],
    }


def test_git_commit_is_unknown_without_the_env_var(
    world: World, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VI_GIT_COMMIT", raising=False)
    harness.run()
    assert world.manifest()["git_commit"] == "unknown"


def test_truncated_cuts_are_recorded_per_pair(world: World) -> None:
    harness = Harness(world, [entry("llm"), entry("plain")])
    harness.engines["llm"] = lambda: Engine("llm", respond=lambda cut: CutResult("t", truncated=cut.index == 1))
    harness.run()
    pairs = world.manifest()["pairs"]
    assert pairs["llm"][world.ids[0]]["truncated_cuts"] == [1]
    assert pairs["plain"][world.ids[0]]["truncated_cuts"] == []


def test_manifest_and_messages_hold_no_transcript_text(world: World) -> None:
    harness = Harness(world, [entry("m1"), entry("m2"), entry("m3")])
    harness.engines["m1"] = lambda: Engine("m1", respond=lambda cut: CutResult(f"{SENTINEL} out", truncated=True))
    harness.engines["m2"] = lambda: Engine("m2", fail_on=1, error=ValueError)  # message "fake failure on call 1"
    harness.load_error["m3"] = RuntimeError(SENTINEL)
    harness.vad = ScriptedVad([(0.0, 1.0)], error=ValueError)
    assert harness.run() == 1
    text = (world.dir / "run.json").read_text(encoding="utf-8")
    assert SENTINEL not in text
    assert "ValueError" in text  # the type is recorded
    for path in world.dir.rglob("run.json"):
        assert SENTINEL not in path.read_text(encoding="utf-8")


def test_engine_error_messages_never_echo_the_exception_text(world: World) -> None:
    harness = Harness(world, [entry("m1")])

    def boom(cut: Cut) -> CutResult:
        raise RuntimeError(SENTINEL)

    harness.engines["m1"] = lambda: Engine("m1", respond=boom)
    assert harness.run() == 1
    pair = world.manifest()["pairs"]["m1"][world.ids[0]]
    assert (pair["error_code"], pair["error_message"]) == (ENGINE_ERROR, "transcription failed: RuntimeError")


# --- the VAD re-run ---


def vad_of(world: World, index: int = 0) -> dict[str, Any]:
    return world.manifest()["recordings"][index]["vad"]


def test_one_dropped_chunk_is_counted_and_every_candidate_runs_the_baseline_segments(
    world: World, harness: Harness
) -> None:
    harness.vad = ScriptedVad([(0.0, 1.0), (1.5, 1.0), (2.6, 0.3)])
    assert harness.run() == 0
    assert vad_of(world) == {"dropped_chunks": 1, "unmatched_segments": 0, "error": None}
    out = json.loads((world.hyp("m1") / f"{world.ids[0]}.json").read_text(encoding="utf-8"))
    assert len(out["segments"]) == 2


def test_one_unmatched_segment_is_counted_while_the_recording_still_runs(world: World, harness: Harness) -> None:
    harness.vad = ScriptedVad([(0.0, 1.0)])
    assert harness.run() == 0
    assert vad_of(world) == {"dropped_chunks": 0, "unmatched_segments": 1, "error": None}
    assert world.manifest()["pairs"]["m1"][world.ids[0]]["status"] == "done"


def test_a_chunk_over_the_limit_split_in_two_matches_two_segments_and_counts_nothing(tmp_path: Path) -> None:
    world = World(tmp_path, count=1, segments=[(0.0, 5.0), (5.0, 8.0)], seconds=8.0, chunk_max_s=5)
    harness = Harness(world, [entry("m1")])
    harness.vad = ScriptedVad([(0.0, 8.0)])
    assert harness.run() == 0
    assert vad_of(world) == {"dropped_chunks": 0, "unmatched_segments": 0, "error": None}
    assert world.manifest()["stt_chunk_max_s"] == 5


def test_a_missing_silero_file_refuses_the_run_and_writes_nothing(world: World, harness: Harness) -> None:
    def missing(root: Path) -> Path:
        raise CompareError(MODEL_NOT_CACHED, "the pinned silero is not cached; run vi compare fetch-models")

    harness.vad_file = missing
    before = world.snapshot()
    with pytest.raises(CompareError) as caught:
        harness.run()
    assert (caught.value.code, caught.value.exit_code) == (MODEL_NOT_CACHED, 2)
    assert "fetch-models" in caught.value.message
    assert world.snapshot() == before
    assert not (world.dir / "hyp").exists()


@pytest.mark.parametrize("where", ["split", "construct"])
def test_a_vad_error_gives_null_counts_and_the_exception_type_and_the_candidates_still_run(
    world: World, harness: Harness, where: str
) -> None:
    if where == "split":
        harness.vad = ScriptedVad(error=ValueError)
    else:
        harness.make_vad_error = ImportError
    assert harness.run() == 0
    expected = "ValueError" if where == "split" else "ImportError"
    for index in range(3):
        assert vad_of(world, index) == {"dropped_chunks": None, "unmatched_segments": None, "error": expected}
    assert all(p["status"] == "done" for p in world.manifest()["pairs"]["m1"].values())


def test_the_vad_is_not_rerun_on_resume_once_recorded_but_an_error_is_retried(world: World, harness: Harness) -> None:
    harness.vad = ScriptedVad([(0.0, 1.0), (1.5, 1.0)])
    harness.run()
    assert harness.vad.calls == 3
    harness.run(resume=True)
    assert harness.vad.calls == 3
    manifest = world.manifest()
    manifest["recordings"][1]["vad"] = {"dropped_chunks": None, "unmatched_segments": None, "error": "ValueError"}
    (world.dir / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    harness.run(resume=True)
    assert harness.vad.calls == 4
    assert vad_of(world, 1) == {"dropped_chunks": 0, "unmatched_segments": 0, "error": None}


# --- baseline problems and per-pair failures ---


@pytest.mark.parametrize(
    "problem", ["missing", "other_version", "other_model", "garbage", "no_segments", "bad_segment"]
)
def test_a_recording_without_a_usable_baseline_fails_its_pairs_with_no_baseline_transcript(
    world: World, harness: Harness, problem: str
) -> None:
    rid = world.ids[1]
    path = world.transcripts / f"{rid}.json"
    if problem == "missing":
        path.unlink()
    elif problem == "other_version":
        world.write_baseline(rid, DEFAULT_SEGMENTS, model_version="sha256:other")
    elif problem == "other_model":
        world.write_baseline(rid, DEFAULT_SEGMENTS, model="someone/else")
    elif problem == "garbage":
        path.write_text("{nope", encoding="utf-8")
    elif problem == "no_segments":
        world.write_baseline(rid, DEFAULT_SEGMENTS, segments="x")
    else:
        world.write_baseline(rid, DEFAULT_SEGMENTS, segments=[{"start": "a", "end": 1}])
    harness.vad = ScriptedVad([(0.0, 1.0)])
    assert harness.run() == 1
    pairs = world.manifest()["pairs"]
    for key in ("m1", "m2"):
        assert pairs[key][rid]["status"] == "failed"
        assert pairs[key][rid]["error_code"] == NO_BASELINE
        assert not (world.hyp(key) / f"{rid}.json").exists()
        assert pairs[key][world.ids[0]]["status"] == "done"
    assert not (world.hyp(registry.BASELINE_KEY) / f"{rid}.json").exists()
    assert vad_of(world, 1)["error"] == NO_BASELINE


def test_one_model_failing_on_one_recording_fails_that_pair_and_the_rest_continue(world: World) -> None:
    harness = Harness(world, [entry("m1"), entry("m2")])
    harness.engines["m1"] = lambda: Engine("m1", fail_on=2)
    assert harness.run() == 1
    pairs = world.manifest()["pairs"]
    failed = pairs["m1"][world.ids[1]]
    assert (failed["status"], failed["error_code"]) == ("failed", ENGINE_ERROR)
    assert "RuntimeError" in failed["error_message"]
    assert [pairs["m1"][r]["status"] for r in world.ids] == ["done", "failed", "done"]
    assert all(p["status"] == "done" for p in pairs["m2"].values())
    assert not (world.hyp("m1") / f"{world.ids[1]}.json").exists()


def test_a_baseline_segment_longer_than_the_model_window_fails_with_cut_too_long(world: World) -> None:
    harness = Harness(world, [entry("short", max_cut_s=0.5), entry("m2")])
    assert harness.run() == 1
    pairs = world.manifest()["pairs"]
    assert {p["error_code"] for p in pairs["short"].values()} == {CUT_TOO_LONG}
    assert all(p["status"] == "done" for p in pairs["m2"].values())


def test_a_changed_audio_file_fails_with_audio_changed(world: World, harness: Harness) -> None:
    write_wav(world.raw / f"{world.ids[2]}.wav", 3.0, 999)
    assert harness.run() == 1
    pair = world.manifest()["pairs"]["m1"][world.ids[2]]
    assert (pair["status"], pair["error_code"]) == ("failed", AUDIO_CHANGED)
    vad = next(r["vad"] for r in world.manifest()["recordings"] if r["recording_id"] == world.ids[2])
    assert vad == {"dropped_chunks": None, "unmatched_segments": None, "error": AUDIO_CHANGED}


def test_a_sample_naming_another_run_is_refused_and_nothing_is_written(world: World, harness: Harness) -> None:
    world.sample["run_id"] = str(uuid.UUID(int=99))
    (world.dir / "sample.json").write_text(json.dumps(world.sample), encoding="utf-8")
    before = world.snapshot()
    with pytest.raises(CompareError) as caught:
        harness.run()
    assert (caught.value.code, caught.value.exit_code) == (SAMPLE_INVALID, 2)
    assert world.snapshot() == before


def test_a_missing_audio_file_and_an_undecodable_one_fail_with_decode_error(world: World, harness: Harness) -> None:
    (world.raw / f"{world.ids[0]}.wav").unlink()
    broken = world.raw / f"{world.ids[1]}.wav"
    broken.write_bytes(b"not audio " * 400)
    world.sample["recordings"][1]["audio_sha256"] = hashlib.sha256(broken.read_bytes()).hexdigest()
    (world.dir / "sample.json").write_text(json.dumps(world.sample), encoding="utf-8")
    assert harness.run() == 1
    pairs = world.manifest()["pairs"]["m1"]
    assert pairs[world.ids[0]]["error_code"] == DECODE_ERROR
    assert pairs[world.ids[1]]["error_code"] == DECODE_ERROR
    assert pairs[world.ids[2]]["status"] == "done"
    assert "OSError" in pairs[world.ids[0]]["error_message"] or "Error" in pairs[world.ids[0]]["error_message"]


def test_an_engine_returning_the_wrong_number_of_results_fails_the_pair(world: World) -> None:
    harness = Harness(world, [entry("m1")])
    harness.engines["m1"] = lambda: Engine("m1", drop_one=True)
    assert harness.run() == 1
    assert world.manifest()["pairs"]["m1"][world.ids[0]]["error_code"] == ENGINE_ERROR


def test_a_model_that_fails_to_load_fails_all_its_pairs_and_the_next_model_runs(world: World, harness: Harness) -> None:
    harness.load_error["m1"] = RuntimeError(SENTINEL)
    assert harness.run() == 1
    pairs = world.manifest()["pairs"]
    assert {p["error_code"] for p in pairs["m1"].values()} == {ENGINE_ERROR}
    assert all("RuntimeError" in p["error_message"] for p in pairs["m1"].values())
    assert all(p["status"] == "done" for p in pairs["m2"].values())


def test_a_compare_error_while_loading_keeps_its_code(world: World, harness: Harness) -> None:
    harness.load_error["m1"] = CompareError(ENGINE_ERROR, "unknown library 'x'")
    assert harness.run() == 1
    pair = world.manifest()["pairs"]["m1"][world.ids[0]]
    assert (pair["error_code"], pair["error_message"]) == (ENGINE_ERROR, "unknown library 'x'")


# --- preconditions ---


@pytest.mark.parametrize("run_id", ["no-such-run", "../escape", "..", ""])
def test_a_missing_run_or_a_bad_run_id_is_run_not_found(world: World, harness: Harness, run_id: str) -> None:
    before = world.snapshot()
    with pytest.raises(CompareError) as caught:
        execute_run(world.settings, run_id, None, False, harness.deps())
    assert (caught.value.code, caught.value.exit_code) == (RUN_NOT_FOUND, 2)
    assert world.snapshot() == before


def test_a_run_folder_linked_outside_the_root_is_run_not_found_and_nothing_is_written(
    world: World, harness: Harness, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "copy"
    world.dir.rename(outside)
    world.dir.symlink_to(outside, target_is_directory=True)
    before = sorted(p.name for p in outside.rglob("*"))
    with pytest.raises(CompareError) as caught:
        harness.run()
    assert (caught.value.code, caught.value.exit_code) == (RUN_NOT_FOUND, 2)
    assert sorted(p.name for p in outside.rglob("*")) == before


def _outside_with_sentinel(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    outside = tmp_path_factory.mktemp("outside")
    sentinel = outside / "keep.tmp"
    sentinel.write_text("x", encoding="utf-8")
    return outside, sentinel


@pytest.mark.parametrize("linked", ["hyp", "model"])
def test_a_linked_hyp_or_model_folder_is_run_not_found_and_nothing_outside_is_touched(
    world: World, harness: Harness, tmp_path_factory: pytest.TempPathFactory, linked: str
) -> None:
    outside, sentinel = _outside_with_sentinel(tmp_path_factory)
    link = world.dir / paths.HYP_DIRNAME
    if linked == "model":
        link.mkdir()
        link /= "m1"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(CompareError) as caught:
        harness.run()
    assert (caught.value.code, caught.value.exit_code) == (RUN_NOT_FOUND, 2)
    assert [p.name for p in outside.iterdir()] == ["keep.tmp"]
    assert sentinel.read_text(encoding="utf-8") == "x"
    assert not (world.dir / "run.json").exists()


def test_a_hyp_folder_linked_to_another_runs_hyp_is_refused(
    world: World, harness: Harness, tmp_path_factory: pytest.TempPathFactory
) -> None:
    other = world.root / str(uuid.uuid7()) / paths.HYP_DIRNAME
    other.mkdir(parents=True)
    (other / "stale.tmp").write_text("x", encoding="utf-8")
    (world.dir / paths.HYP_DIRNAME).symlink_to(other, target_is_directory=True)
    with pytest.raises(CompareError) as caught:
        harness.run()
    assert caught.value.code == RUN_NOT_FOUND
    assert [p.name for p in other.iterdir()] == ["stale.tmp"]


def test_a_run_folder_without_sample_json_is_run_not_found(world: World, harness: Harness) -> None:
    (world.dir / "sample.json").unlink()
    with pytest.raises(CompareError) as caught:
        harness.run()
    assert caught.value.code == RUN_NOT_FOUND
    assert not (world.dir / "run.json").exists()


def test_a_malformed_sample_is_sample_invalid(world: World, harness: Harness) -> None:
    (world.dir / "sample.json").write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
    with pytest.raises(CompareError) as caught:
        harness.run()
    assert (caught.value.code, caught.value.exit_code) == (SAMPLE_INVALID, 2)
    assert not (world.dir / "run.json").exists()


def test_a_model_selection_error_changes_nothing(world: World, harness: Harness) -> None:
    before = world.snapshot()
    with pytest.raises(CompareError) as caught:
        harness.run(keys=["nope"])
    assert caught.value.code == UNKNOWN_MODEL
    assert world.snapshot() == before


def test_a_model_that_is_not_cached_refuses_the_run_before_anything_is_written(world: World, harness: Harness) -> None:
    def deps() -> RunDeps:
        real = Harness.deps(harness)

        def model_dir(e: ModelEntry, root: Path) -> Path:
            if e.key == "m2":
                raise CompareError(MODEL_NOT_CACHED, "m2 is not cached; run vi compare fetch-models")
            return root / e.key

        real.model_dir = model_dir
        return real

    before = world.snapshot()
    with pytest.raises(CompareError) as caught:
        execute_run(world.settings, world.run_id, None, False, deps())
    assert (caught.value.code, caught.value.exit_code) == (MODEL_NOT_CACHED, 2)
    assert "fetch-models" in caught.value.message
    assert world.snapshot() == before
    assert harness.loaded == []


def test_the_default_seams_refuse_an_empty_cache_with_model_not_cached(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "empty-hf"))
    before = world.snapshot()
    with pytest.raises(CompareError) as caught:
        execute_run(world.settings, world.run_id, [registry.DEFAULT_SET[0]], False)
    assert caught.value.code == MODEL_NOT_CACHED
    assert "fetch-models" in caught.value.message
    assert world.snapshot() == before
    assert fetch.cached_vad and run_mod.RunDeps().select is registry.select_models


# --- started runs and resume ---


def test_run_without_resume_on_a_started_run_exits_2_and_changes_nothing(world: World, harness: Harness) -> None:
    harness.run()
    before = world.snapshot()
    loads = len(harness.loaded)
    with pytest.raises(CompareError) as caught:
        harness.run()
    assert (caught.value.code, caught.value.exit_code) == (RUN_ALREADY_STARTED, 2)
    assert world.snapshot() == before
    assert len(harness.loaded) == loads


@pytest.mark.parametrize("change", ["revision", "decoding", "versions"])
def test_resume_with_a_changed_revision_decoding_or_library_version_is_run_params_changed(
    world: World, change: str
) -> None:
    harness = Harness(world, [entry("m1"), entry("m2")])
    harness.run()
    if change == "revision":
        harness.entries["m2"] = entry("m2", revision="b" * 40)
    elif change == "decoding":
        harness.entries["m1"] = entry("m1", decoding={"beam_size": 1})
    else:
        harness.versions = {"pkg": "2.0"}
    before = world.snapshot()
    with pytest.raises(CompareError) as caught:
        harness.run(resume=True)
    assert (caught.value.code, caught.value.exit_code) == (RUN_PARAMS_CHANGED, 2)
    assert world.snapshot() == before


def test_resume_with_a_changed_chunk_limit_is_run_params_changed(world: World) -> None:
    harness = Harness(world, [entry("m1")])
    harness.run()
    world.settings = world.settings.model_copy(update={"STT_CHUNK_MAX_S": 20})
    before = world.snapshot()
    with pytest.raises(CompareError) as caught:
        harness.run(resume=True)
    assert (caught.value.code, caught.value.exit_code) == (RUN_PARAMS_CHANGED, 2)
    assert world.snapshot() == before


def test_resume_of_an_unreadable_manifest_refuses_and_so_does_a_plain_run(world: World, harness: Harness) -> None:
    (world.dir / "run.json").write_text("{broken", encoding="utf-8")
    for resume, code in ((False, RUN_ALREADY_STARTED), (True, RUN_PARAMS_CHANGED)):
        with pytest.raises(CompareError) as caught:
            harness.run(resume=resume)
        assert caught.value.code == code
    assert (world.dir / "run.json").read_text(encoding="utf-8") == "{broken"


def test_a_kill_in_the_middle_of_a_model_leaves_only_finished_files_and_resume_runs_the_rest(tmp_path: Path) -> None:
    world = World(tmp_path, count=20)
    harness = Harness(world, [entry("m1")])
    first = Engine("m1", interrupt_on=8)
    harness.engines["m1"] = lambda: first
    with pytest.raises(Interrupt):
        harness.run()
    assert first.closed
    files = sorted(p.name for p in world.hyp("m1").iterdir())
    assert files == sorted(
        f"{rid}.json" for rid in world.ids[:7]
    )  # exactly the 7 finished files, no partial or temp file
    pairs = world.manifest()["pairs"]["m1"]
    assert [pairs[r]["status"] for r in world.ids[:8]] == ["done"] * 7 + ["running"]
    assert all(pairs[r]["status"] == "pending" for r in world.ids[8:])
    assert world.manifest()["ended_at"] is None
    mtimes = {p.name: p.stat().st_mtime_ns for p in world.hyp("m1").iterdir()}

    second = Engine("m1")
    harness.engines["m1"] = lambda: second
    assert harness.run(resume=True) == 0
    assert second.calls == 13
    assert {p.name: p.stat().st_mtime_ns for p in world.hyp("m1").iterdir() if p.name in mtimes} == mtimes
    assert len(list(world.hyp("m1").iterdir())) == 20
    assert all(p["status"] == "done" for p in world.manifest()["pairs"]["m1"].values())


def test_a_done_pair_with_a_missing_or_broken_file_runs_again(world: World) -> None:
    harness = Harness(world, [entry("m1")])
    harness.run()
    (world.hyp("m1") / f"{world.ids[0]}.json").unlink()
    (world.hyp("m1") / f"{world.ids[1]}.json").write_text("{half a fi", encoding="utf-8")
    again = Engine("m1")
    harness.engines["m1"] = lambda: again
    assert harness.run(resume=True) == 0
    assert again.calls == 2
    for rid in world.ids:
        assert json.loads((world.hyp("m1") / f"{rid}.json").read_text(encoding="utf-8"))["segments"]


def test_a_failed_pair_runs_again_and_its_new_status_replaces_the_failure(world: World) -> None:
    harness = Harness(world, [entry("m1")])
    harness.engines["m1"] = lambda: Engine("m1", fail_on=2)
    assert harness.run() == 1
    again = Engine("m1")
    harness.engines["m1"] = lambda: again
    assert harness.run(resume=True) == 0
    assert again.calls == 1
    pair = world.manifest()["pairs"]["m1"][world.ids[1]]
    assert (pair["status"], pair["error_code"], pair["error_message"]) == ("done", None, None)


def test_a_leftover_temp_file_is_deleted_on_resume(world: World) -> None:
    harness = Harness(world, [entry("m1")])
    harness.run()
    leftover = world.hyp("m1") / f".{world.ids[0]}.json.abc123.tmp"
    leftover.write_text("{part", encoding="utf-8")
    harness.run(resume=True)
    assert not leftover.exists()


def test_resume_with_everything_done_loads_no_model(world: World, harness: Harness) -> None:
    harness.run()
    loads = len(harness.loaded)
    assert harness.run(resume=True) == 0
    assert len(harness.loaded) == loads


def test_resume_with_an_added_model_runs_only_that_model(world: World, harness: Harness) -> None:
    harness.run(keys=["m1"])
    assert harness.run(keys=["m1", "m2"], resume=True) == 0
    assert harness.loaded == [("m1", 2), ("m2", 2)]
    manifest = world.manifest()
    assert [m["key"] for m in manifest["models"]] == ["m1", "m2"]
    assert all(p["status"] == "done" for p in manifest["pairs"]["m2"].values())


def test_models_option_selects_candidates(world: World, harness: Harness) -> None:
    assert harness.run(keys=["m2"]) == 0
    assert list(world.manifest()["pairs"]) == ["m2"]
    assert not world.hyp("m1").exists()


# --- the command and the real seams ---


def _app() -> typer.Typer:
    app = typer.Typer()
    app.command()(run_command)
    return app


def test_command_maps_results_to_exit_codes_and_sets_hf_offline(monkeypatch: pytest.MonkeyPatch, world: World) -> None:
    calls: list[tuple[str, list[str] | None, bool, float]] = []
    result: list[Any] = [0]

    def fake(settings: Settings, run: str, keys: list[str] | None, resume: bool, cooldown_s: float = 0.0) -> int:
        calls.append((run, keys, resume, cooldown_s))
        outcome = result[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(run_mod, "execute_run", fake)
    monkeypatch.setattr(run_mod, "get_settings", lambda: world.settings)
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    runner = CliRunner()
    ok = runner.invoke(_app(), ["RUN1", "--models", "a, b", "--resume", "--cooldown", "180"])
    assert ok.exit_code == 0
    assert calls == [("RUN1", ["a", "b"], True, 180)]
    assert runner.invoke(_app(), ["RUN1", "--cooldown", "-1"]).exit_code == 2  # no negative pause
    assert run_mod.os.environ["HF_HUB_OFFLINE"] == "1"
    result[0] = 1
    assert runner.invoke(_app(), ["RUN1"]).exit_code == 1
    result[0] = CompareError(RUN_NOT_FOUND, "no such run")
    refused = runner.invoke(_app(), ["RUN1"])
    assert refused.exit_code == 2
    assert "run_not_found" in refused.output


def test_real_seams_are_usable() -> None:
    assert run_mod._peak_rss_mb() > 0
    assert run_mod._sherpa_version() is None or isinstance(run_mod._sherpa_version(), str)


def test_run_module_loads_no_compare_extra_library() -> None:
    import subprocess
    import sys

    heavy = "{'torch', 'transformers', 'faster_whisper'}"
    code = f"import sys, voiceintake.compare.run; sys.exit(int(bool({heavy} & set(sys.modules))))"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0  # noqa: S603


def test_the_cooldown_pauses_between_pairs_and_stays_out_of_the_timings(world: World) -> None:
    harness = Harness(world, [entry("m1"), entry("m2")])
    assert harness.run(cooldown_s=180) == 0
    pairs = 2 * len(world.ids)
    assert harness.slept == [180] * (pairs - 1)  # between pairs, across models, none before the first
    manifest = world.manifest()
    assert manifest["cooldown_s"] == 180
    assert all(p["processing_s"] == 1.0 for model in manifest["pairs"].values() for p in model.values())


def test_no_cooldown_by_default(world: World, harness: Harness) -> None:
    assert harness.run() == 0
    assert harness.slept == []
    assert world.manifest()["cooldown_s"] == 0
