# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare run RUN`: candidate transcription of the sample (design D3, D5, D6, D12).

Order of work: preconditions (nothing is written until they all pass), the manifest, the baseline copy into `hyp/`,
the VAD re-run per recording, then one candidate model at a time over every recording. One `(model, recording)` pair
is the unit of work and of resume: its output goes to a temp file and is renamed into place, and the pair is marked
`done` in `run.json` (itself rewritten by temp file and rename) right after.

This module imports no compare-extra library; `engines.factory.load_engine` imports the heavy ones when a model loads.
`run.json` and every message hold ids, hashes, counts, codes and exception type names, never transcript text (ADR-0016).
"""

import hashlib
import json
import os
import resource
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Annotated, Any

import typer

from voiceintake.compare import fetch, paths, registry
from voiceintake.compare import manifest as mf
from voiceintake.compare.cuts import build_cuts, check_cut_lengths
from voiceintake.compare.engines import factory
from voiceintake.compare.engines.base import Cut, CutEngine
from voiceintake.compare.errors import (
    AUDIO_CHANGED,
    DECODE_ERROR,
    ENGINE_ERROR,
    EXIT_OK,
    EXIT_SOME_FAILED,
    NO_BASELINE,
    RUN_ALREADY_STARTED,
    RUN_NOT_FOUND,
    RUN_PARAMS_CHANGED,
    SAMPLE_INVALID,
    CompareError,
)
from voiceintake.compare.registry import ModelEntry
from voiceintake.compare.sample import Sample, SampleInvalid, SampleRecording, load_sample
from voiceintake.compare.vad_check import rerun_vad
from voiceintake.config import Settings, get_settings
from voiceintake.stt.audio import TARGET_RATE, decode_audio
from voiceintake.stt.engine import DecodeError
from voiceintake.stt.parakeet import SherpaVad, Vad


def _peak_rss_mb() -> float:
    """The process's peak resident set so far, in MiB (Linux reports KiB). It never goes down within a process."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def _sherpa_version() -> str | None:
    try:
        return metadata.version("sherpa-onnx")
    except metadata.PackageNotFoundError:
        return None


@dataclass
class RunDeps:
    """The seams of `execute_run`; tests replace them, the defaults are the real thing."""

    load_engine: Callable[[str, str, Path, int, Mapping[str, object]], CutEngine] = factory.load_engine
    make_vad: Callable[[Path, float], Vad] = SherpaVad
    model_dir: Callable[[ModelEntry, Path], Path] = fetch.cached_model_dir
    vad_file: Callable[[Path], Path] = fetch.cached_vad
    select: Callable[[list[str] | None], list[ModelEntry]] = registry.select_models
    versions: Callable[[ModelEntry], dict[str, str | None]] = registry.library_versions
    cache_root: Callable[[], Path] = paths.model_cache_root
    monotonic: Callable[[], float] = time.perf_counter
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    peak_rss_mb: Callable[[], float] = _peak_rss_mb
    sherpa_version: Callable[[], str | None] = _sherpa_version
    sleep: Callable[[float], None] = time.sleep


@dataclass
class _Baseline:
    payload: dict[str, Any] | None = None
    cuts: list[Cut] = field(default_factory=list)
    provenance: dict[str, Any] | None = None
    error: str | None = None


def _output_ok(path: Path) -> bool:
    """A pair's output file exists and parses as a transcript object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return False
    return isinstance(data, dict) and isinstance(data.get("segments"), list)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_baseline(transcripts_dir: Path, recording_id: str, identity: tuple[str, str]) -> _Baseline:
    """`transcriptions/<id>.json` (never `_superseded/`): the baseline model's transcript, with usable cuts."""
    try:
        data = json.loads((transcripts_dir / f"{recording_id}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _Baseline(error="the baseline transcript is missing")
    except OSError, ValueError:
        return _Baseline(error="the baseline transcript cannot be read")
    if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
        return _Baseline(error="the baseline transcript is malformed")
    provenance = {k: data.get(k) for k in ("engine", "model", "model_version")}
    if (data.get("model"), data.get("model_version")) != identity:
        return _Baseline(provenance=provenance, error="the transcript was made by another model or version")
    try:
        cuts = build_cuts(data["segments"])
    except KeyError, TypeError, ValueError:
        return _Baseline(provenance=provenance, error="the baseline transcript has malformed segments")
    return _Baseline(payload=data, cuts=cuts, provenance=provenance)


def _words(words: Any) -> list[dict[str, Any]]:
    return [{"start": w.start, "end": w.end, "text": w.text} for w in words or ()]


def _baseline_output(payload: dict[str, Any]) -> dict[str, Any]:
    """The production transcript plus per-segment `avg_logprob` and `no_speech_prob`, null (production has none)."""
    out = dict(payload)
    out["segments"] = [{**seg, "avg_logprob": None, "no_speech_prob": None} for seg in payload["segments"]]
    return out


def _model_record(entry: ModelEntry, versions: dict[str, str | None]) -> dict[str, Any]:
    return {
        "key": entry.key,
        "family": entry.family,
        "repo": entry.repo,
        "revision": entry.revision,
        "licence": entry.licence,
        "library": entry.library,
        "library_versions": versions,
        "decoding": json.loads(json.dumps(dict(entry.decoding))),
        "max_cut_s": entry.max_cut_s,
    }


def _exc_type(exc: BaseException) -> str:
    return type(exc).__name__


class _Run:
    def __init__(
        self,
        settings: Settings,
        deps: RunDeps,
        run_dir: Path,
        sample: Sample,
        entries: list[ModelEntry],
        vad_model: Path,
        cooldown_s: float = 0.0,
    ):
        self.settings = settings
        self.deps = deps
        self.dir = run_dir
        self.sample = sample
        self.entries = entries
        self._vad_model = vad_model
        self.manifest_path = run_dir / paths.MANIFEST_FILE
        self.hyp = run_dir / paths.HYP_DIRNAME
        self.manifest: dict[str, Any] = {}
        self.baselines: dict[str, _Baseline] = {}
        self.base_entry = registry.baseline_entry()
        self.vad: Vad | None = None
        self.cooldown_s = cooldown_s
        self._pairs_run = 0  # pairs transcribed by this process; the cooldown goes between them

    # -- manifest -----------------------------------------------------------------------------------------------

    def save(self) -> None:
        mf.write_json_atomic(self.manifest_path, self.manifest)

    def init_manifest(self, existing: dict[str, Any] | None, records: list[dict[str, Any]]) -> None:
        sample = self.sample
        manifest = existing or {
            "schema_version": mf.SCHEMA_VERSION,
            "run_id": sample.run_id,
            "started_at": self.deps.now().isoformat(),
            "git_commit": os.environ.get("VI_GIT_COMMIT") or "unknown",
            "stt_chunk_max_s": self.settings.STT_CHUNK_MAX_S,
            "sherpa_onnx_version": self.deps.sherpa_version(),
            "models": [],
            "pairs": {},
        }
        manifest["ended_at"] = None
        manifest["sample"] = {
            "created_at": sample.created_at,
            "limit": sample.limit,
            "explicit_recordings": sample.explicit_recordings,
            "seed": sample.seed,
            "groups": sample.group_counts,
            "qualifying": sample.qualifying,
            "left_out_other_model": sample.left_out_other_model,
        }
        manifest["baseline"] = {
            "key": self.base_entry.key,
            "repo": self.base_entry.repo,
            "licence": self.base_entry.licence,
            "model_name": sample.baseline_model_name,
            "model_version": sample.baseline_model_version,
            "engine": sample.baseline_engine,
        }
        by_key = {m["key"]: m for m in manifest["models"]}
        for record in records:
            by_key[record["key"]] = record
        manifest["models"] = list(by_key.values())
        old_vad = {r["recording_id"]: r.get("vad") for r in manifest.get("recordings", [])}
        manifest["recordings"] = [
            {
                "recording_id": rec.recording_id,
                "audio_sha256": rec.audio_sha256,
                "duration_s": rec.duration_s,
                "baseline": self.baselines[rec.recording_id].provenance,
                "vad": old_vad.get(rec.recording_id),
            }
            for rec in sample.recordings
        ]
        for entry in self.entries:
            per_model = manifest["pairs"].setdefault(entry.key, {})
            for rec in sample.recordings:
                per_model.setdefault(rec.recording_id, mf.new_pair())
        self.manifest = manifest
        self.save()

    def _recording_record(self, recording_id: str) -> dict[str, Any]:
        return next(r for r in self.manifest["recordings"] if r["recording_id"] == recording_id)

    # -- steps --------------------------------------------------------------------------------------------------

    def cleanup_temp(self) -> None:
        if self.hyp.is_dir():
            for leftover in self.hyp.rglob("*.tmp"):
                if leftover.is_file():
                    leftover.unlink(missing_ok=True)

    def copy_baseline(self) -> None:
        folder = self.hyp / self.base_entry.key
        folder.mkdir(parents=True, exist_ok=True)
        for rec in self.sample.recordings:
            payload = self.baselines[rec.recording_id].payload
            if payload is not None:
                mf.write_json_atomic(folder / f"{rec.recording_id}.json", _baseline_output(payload), ensure_ascii=False)

    def _audio_path(self, rec: SampleRecording) -> Path:
        return Path(self.settings.RAW_DATA_DIR) / rec.audio_file

    def vad_pass(self, chunk_max_s: float) -> None:
        for rec in self.sample.recordings:
            record = self._recording_record(rec.recording_id)
            old = record.get("vad")
            if old and old.get("dropped_chunks") is not None:
                continue  # recorded by an earlier start of this run
            base = self.baselines[rec.recording_id]
            vad: dict[str, Any] = {"dropped_chunks": None, "unmatched_segments": None, "error": None}
            if base.error is not None:
                vad["error"] = NO_BASELINE
            else:
                try:
                    if _sha256(self._audio_path(rec)) != rec.audio_sha256:
                        raise CompareError(AUDIO_CHANGED, "the audio no longer matches the sampled sha256")
                    if self.vad is None:
                        self.vad = self.deps.make_vad(self._vad_model, chunk_max_s)
                    samples = decode_audio(self._audio_path(rec), TARGET_RATE)
                    counts = rerun_vad(self.vad, samples, base.cuts, chunk_max_s)
                    vad.update(dropped_chunks=counts.dropped_chunks, unmatched_segments=counts.unmatched_segments)
                except CompareError as exc:
                    vad["error"] = exc.code
                except Exception as exc:  # the candidates still run; the type is the diagnostic
                    vad["error"] = _exc_type(exc)
            record["vad"] = vad
            self.save()

    def _skippable(self, key: str, rid: str) -> bool:
        pair = self.manifest["pairs"][key][rid]
        return pair["status"] == mf.DONE and _output_ok(self.hyp / key / f"{rid}.json")

    def _fail(self, key: str, rid: str, code: str, message: str) -> None:
        pair = self.manifest["pairs"][key][rid]
        pair.update(status=mf.FAILED, error_code=code, error_message=message)
        self.save()

    def run_model(self, entry: ModelEntry, model_dir: Path) -> None:
        todo = [rec for rec in self.sample.recordings if not self._skippable(entry.key, rec.recording_id)]
        for rec in todo:  # a re-run replaces the earlier status, failure included
            self.manifest["pairs"][entry.key][rec.recording_id] = mf.new_pair()
        if not todo:
            return
        try:
            engine = self.deps.load_engine(
                entry.library, entry.key, model_dir, self.settings.COMPARE_THREADS, entry.decoding
            )
        except CompareError as exc:
            for rec in todo:
                self._fail(entry.key, rec.recording_id, exc.code, exc.message)
            return
        except Exception as exc:
            for rec in todo:
                self._fail(entry.key, rec.recording_id, ENGINE_ERROR, f"the model failed to load: {_exc_type(exc)}")
            return
        try:
            for rec in todo:
                if self._pairs_run and self.cooldown_s > 0:
                    self.deps.sleep(self.cooldown_s)  # outside the timed section, so the RTF is unchanged
                self._pairs_run += 1
                self.run_pair(engine, entry, rec)
        finally:
            engine.close()

    def run_pair(self, engine: CutEngine, entry: ModelEntry, rec: SampleRecording) -> None:
        key, rid = entry.key, rec.recording_id
        base = self.baselines[rid]
        if base.payload is None:
            self._fail(key, rid, NO_BASELINE, base.error or "no baseline transcript")
            return
        self.manifest["pairs"][key][rid]["status"] = mf.RUNNING
        self.save()
        try:
            self._transcribe(engine, entry, rec, base)
        except CompareError as exc:
            self._fail(key, rid, exc.code, exc.message)
        except Exception as exc:  # BaseException (an interrupt) propagates and leaves the pair `running`
            self._fail(key, rid, ENGINE_ERROR, f"transcription failed: {_exc_type(exc)}")

    def _transcribe(self, engine: CutEngine, entry: ModelEntry, rec: SampleRecording, base: _Baseline) -> None:
        key, rid = entry.key, rec.recording_id
        audio_path = self._audio_path(rec)
        try:
            actual = _sha256(audio_path)
        except OSError as exc:
            raise CompareError(DECODE_ERROR, f"cannot read the audio: {_exc_type(exc)}") from None
        if actual != rec.audio_sha256:
            raise CompareError(AUDIO_CHANGED, "the audio no longer matches the sampled sha256")
        try:
            audio = decode_audio(audio_path, TARGET_RATE)
        except (DecodeError, OSError) as exc:
            raise CompareError(DECODE_ERROR, f"cannot decode the audio: {_exc_type(exc)}") from None
        check_cut_lengths(base.cuts, entry.max_cut_s)
        started = self.deps.monotonic()
        results = engine.transcribe_cuts(audio, base.cuts)
        processing = self.deps.monotonic() - started
        if len(results) != len(base.cuts):
            raise CompareError(ENGINE_ERROR, f"the engine returned {len(results)} results for {len(base.cuts)} cuts")
        payload = {k: v for k, v in (base.payload or {}).items() if k != "segments"}
        # the baseline's detected language is not the candidate's; no candidate reports one per recording
        payload.update(engine=entry.library, model=entry.repo, model_version=entry.revision, language=None)
        payload["segments"] = [
            {
                "start": cut.start,
                "end": cut.end,
                "text": result.text,
                "words": _words(result.words),
                "avg_logprob": result.avg_logprob,
                "no_speech_prob": result.no_speech_prob,
            }
            for cut, result in zip(base.cuts, results, strict=True)
        ]
        target = self.hyp / key / f"{rid}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        mf.write_json_atomic(target, payload, ensure_ascii=False)
        audio_s = len(audio) / TARGET_RATE
        self.manifest["pairs"][key][rid].update(
            status=mf.DONE,
            processing_s=processing,
            audio_s=audio_s,
            rtf=processing / audio_s,
            peak_rss_mb=self.deps.peak_rss_mb(),
            truncated_cuts=[cut.index for cut, result in zip(base.cuts, results, strict=True) if result.truncated],
        )
        self.save()

    def exit_code(self) -> int:
        pairs = self.manifest["pairs"]
        done = all(
            pairs[e.key][r.recording_id]["status"] == mf.DONE for e in self.entries for r in self.sample.recordings
        )
        return EXIT_OK if done else EXIT_SOME_FAILED


def execute_run(
    settings: Settings,
    run_id: str,
    keys: list[str] | None,
    resume: bool,
    deps: RunDeps | None = None,
    cooldown_s: float = 0.0,
) -> int:
    """Run the candidates over the sample; returns 0 (every pair done) or 1. Raises `CompareError` (exit 2) with nothing
    written when a precondition fails."""
    deps = deps or RunDeps()
    root = paths.comparisons_root(settings.RAW_DATA_DIR)
    if not run_id or Path(run_id).name != run_id or run_id in {".", ".."}:
        raise CompareError(RUN_NOT_FOUND, "the run id is not a run folder name")
    run_dir = paths.checked_run_dir(root, run_id)
    if run_dir is None:
        raise CompareError(RUN_NOT_FOUND, "the run folder is not inside the comparisons directory")
    try:
        sample = load_sample(run_dir / paths.SAMPLE_FILE)
    except SampleInvalid as exc:
        raise CompareError(SAMPLE_INVALID, str(exc)) from None
    if sample.run_id != run_id:  # every output path is built from the folder; a copied sample.json must not redirect it
        raise CompareError(SAMPLE_INVALID, f"sample.json names run {sample.run_id}, not the folder {run_id}")
    entries = deps.select(keys)
    if not paths.hyp_dirs_inside(run_dir, [registry.baseline_entry().key, *(e.key for e in entries)]):
        raise CompareError(RUN_NOT_FOUND, "the run's hyp folder or a model folder in it is linked outside the run")
    cache_root = deps.cache_root()
    model_dirs: dict[str, Path] = {}
    for entry in entries:  # model_not_cached names `vi compare fetch-models`
        model_dirs[entry.key] = deps.model_dir(entry, cache_root)
    vad_model = deps.vad_file(cache_root)
    manifest_path = run_dir / paths.MANIFEST_FILE
    try:
        existing = mf.read_manifest(manifest_path)
    except OSError, ValueError:
        existing = {}  # unreadable: treated as started, so it is never overwritten silently
    started = existing is not None and (not existing or mf.has_pair_statuses(existing))
    records = [_model_record(e, deps.versions(e)) for e in entries]
    if started and not resume:
        raise CompareError(RUN_ALREADY_STARTED, f"{run_id} already has pair statuses; use --resume to continue it")
    if started and (not existing or mf.changed_models(existing, records)):
        changed = ", ".join(mf.changed_models(existing or {}, records)) or "run.json is unreadable"
        raise CompareError(RUN_PARAMS_CHANGED, f"revision, decoding or library versions changed for: {changed}")
    previous_limit = existing.get("stt_chunk_max_s") if started and existing else None
    if previous_limit is not None and float(previous_limit) != float(settings.STT_CHUNK_MAX_S):
        # the kept VAD counts were made under the old limit; one run never mixes two setups (design D6)
        raise CompareError(
            RUN_PARAMS_CHANGED, f"STT_CHUNK_MAX_S changed from {previous_limit} to {settings.STT_CHUNK_MAX_S}"
        )

    run = _Run(settings, deps, run_dir, sample, entries, vad_model, cooldown_s)
    identity = (sample.baseline_model_name, sample.baseline_model_version)
    transcripts = Path(settings.TRANSCRIPTS_DIR)
    run.baselines = {r.recording_id: _read_baseline(transcripts, r.recording_id, identity) for r in sample.recordings}
    run.init_manifest(existing if started else None, records)
    run.manifest["cooldown_s"] = cooldown_s  # information only: the pause between pairs of the latest start
    run.cleanup_temp()
    run.copy_baseline()
    run.vad_pass(float(settings.STT_CHUNK_MAX_S))
    for entry in entries:
        run.run_model(entry, model_dirs[entry.key])
    run.manifest["ended_at"] = deps.now().isoformat()
    run.save()
    return run.exit_code()


def run_command(
    run: Annotated[str, typer.Argument(help="The run id (the folder under comparisons/).")],
    models: Annotated[
        str | None, typer.Option("--models", help="Comma-separated candidate keys (default: all five).")
    ] = None,
    resume: Annotated[bool, typer.Option("--resume", help="Continue a started run, skipping finished pairs.")] = False,
    cooldown: Annotated[
        int,
        typer.Option(
            "--cooldown", min=0, help="Seconds to pause between pairs so the CPU can cool (not counted in the timings)."
        ),
    ] = 0,
) -> None:
    """Transcribe the sample's baseline cuts with each candidate model (offline) and write comparisons/<run>/hyp/."""
    os.environ["HF_HUB_OFFLINE"] = "1"  # the run makes no network calls (spec "Offline execution after model download")
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    try:
        code = execute_run(get_settings(), run, registry.parse_models_option(models), resume, cooldown_s=cooldown)
    except CompareError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from exc
    typer.echo(f"run {run}: " + ("all pairs done" if code == EXIT_OK else "some pairs failed; see run.json"))
    if code != EXIT_OK:
        raise typer.Exit(code=code)
