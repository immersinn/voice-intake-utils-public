# SPDX-License-Identifier: AGPL-3.0-or-later
"""Download, seed, verify and look up the pinned model snapshots (design D2, D4; spec "Offline execution").

Cache layout under `paths.model_cache_root()`:

- `models/<key>/` holds the whole snapshot at the registry revision as real files (`local_dir`, never the hub cache's
  symlinks: onnxruntime refuses external weights reached through them), and `models/<key>/.vi-complete`, which holds the
  verified revision and is written last;
- `vad/silero_vad.onnx` is the pinned Silero file for the VAD re-run.

`cached_model_dir` and `cached_vad` are what `vi compare run` calls: they never touch the network. `huggingface_hub` (a
`compare`-extra library) is imported only inside `default_hub`.
"""

import hashlib
import importlib
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from voiceintake.compare.errors import DOWNLOAD_FAILED, EXIT_USAGE, MODEL_NOT_CACHED, CompareError
from voiceintake.compare.registry import CANDIDATES, ModelEntry
from voiceintake.compare.vad_pin import PINS, Downloader, ensure_vad
from voiceintake.stt.engine import ModelDownloadError

MODELS_DIRNAME = "models"
VAD_DIRNAME = "vad"
MARKER = ".vi-complete"
NEEDS_COMPARE_IMAGE = "needs the compare image: make compare ARGS=fetch-models"
_CHUNK = 1 << 20

STATUS_CACHED = "cached"  # the marker already named the registry revision
STATUS_VERIFIED = "verified"  # the folder was complete already; the marker was written
STATUS_SEEDED = "seeded"  # complete after copying from the seed folder
STATUS_DOWNLOADED = "downloaded"
STATUS_FAILED = "failed"


@dataclass(frozen=True)
class RemoteFile:
    name: str
    size: int
    sha256: str | None  # only LFS files carry one


class Hub(Protocol):
    def list_files(self, repo: str, revision: str) -> list[RemoteFile]: ...

    def download(self, repo: str, revision: str, local_dir: Path) -> None: ...


class _HuggingFaceHub:
    """`Hub` over huggingface_hub. The module is imported by `default_hub`, typed `Any`."""

    def __init__(self, module: Any) -> None:
        self._hf = module

    def list_files(self, repo: str, revision: str) -> list[RemoteFile]:
        info: Any = self._hf.HfApi().model_info(repo, revision=revision, files_metadata=True)
        files: list[RemoteFile] = []
        for sibling in info.siblings or []:
            lfs = getattr(sibling, "lfs", None)
            size = lfs.size if lfs is not None else sibling.size
            files.append(RemoteFile(sibling.rfilename, int(size), lfs.sha256 if lfs is not None else None))
        return files

    def download(self, repo: str, revision: str, local_dir: Path) -> None:
        self._hf.snapshot_download(repo_id=repo, revision=revision, local_dir=str(local_dir))


def default_hub() -> Hub:
    try:
        module: Any = importlib.import_module("huggingface_hub")
    except ImportError as exc:
        raise CompareError(DOWNLOAD_FAILED, NEEDS_COMPARE_IMAGE, EXIT_USAGE) from exc
    return _HuggingFaceHub(module)


def models_dir(cache_root: Path, entry: ModelEntry) -> Path:
    return Path(cache_root) / MODELS_DIRNAME / entry.key


def vad_dir(cache_root: Path) -> Path:
    return Path(cache_root) / VAD_DIRNAME


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(_CHUNK):
            digest.update(block)
    return digest.hexdigest()


def _marker_revision(directory: Path) -> str | None:
    try:
        return (directory / MARKER).read_text().strip()
    except OSError:
        return None


def is_cached(entry: ModelEntry, cache_root: Path) -> bool:
    """True when the folder's marker names the registry revision. Offline, no hashing."""
    return _marker_revision(models_dir(cache_root, entry)) == entry.revision


def cached_model_dir(entry: ModelEntry, cache_root: Path) -> Path:
    """The folder of the verified snapshot, or `model_not_cached` (exit 2) when it is missing or at another revision."""
    directory = models_dir(cache_root, entry)
    found = _marker_revision(directory)
    if found != entry.revision:
        why = "is not cached" if found is None else f"is cached at revision {found[:12]}, not {entry.revision[:12]}"
        raise CompareError(MODEL_NOT_CACHED, f"{entry.key} {why}; run vi compare fetch-models")
    return directory


def cached_vad(cache_root: Path) -> Path:
    """The pinned Silero file, or `model_not_cached` when it is missing or its sha256 is not the pin."""
    path = vad_dir(cache_root) / PINS.vad_name
    try:
        ok = path.is_file() and _sha256(path) == PINS.vad_sha256
    except OSError:
        ok = False
    if not ok:
        raise CompareError(MODEL_NOT_CACHED, f"the pinned {PINS.vad_name} is not cached; run vi compare fetch-models")
    return path


def verify_snapshot(directory: Path, files: Iterable[RemoteFile]) -> list[str]:
    """Names of the files that are missing or wrong: a size differs, or an LFS file's sha256 differs."""
    problems: list[str] = []
    for remote in files:
        path = directory / remote.name
        try:
            if not path.is_file() or path.stat().st_size != remote.size:
                problems.append(remote.name)
            elif remote.sha256 is not None and _sha256(path) != remote.sha256:
                problems.append(remote.name)
        except OSError:
            problems.append(remote.name)
    return problems


# -- seeding -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SeedSource:
    path: Path
    layout: str  # "local_dir" or "hub"


@dataclass
class SeedScan:
    sources: dict[str, SeedSource] = field(default_factory=dict)  # registry key -> where its snapshot is
    ignored: list[str] = field(default_factory=list)  # folders at a revision the registry does not pin
    vad: Path | None = None


def _local_commits(folder: Path) -> set[str] | None:
    """The commit hashes in a `local_dir` download's `.cache/huggingface/download/*.metadata`; None if it has none."""
    meta_dir = folder / ".cache" / "huggingface" / "download"
    commits: set[str] = set()
    try:
        for meta in meta_dir.glob("*.metadata"):
            lines = meta.read_text().splitlines()
            if lines and lines[0].strip():
                commits.add(lines[0].strip())
    except OSError:
        return None
    return commits or None


def _children(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.is_dir())
    except OSError:
        return []


def _find_vad(seed_dir: Path) -> Path | None:
    for candidate in sorted(seed_dir.rglob(PINS.vad_name)):
        try:
            if candidate.is_file() and _sha256(candidate) == PINS.vad_sha256:
                return candidate
        except OSError:
            continue
    return None


def scan_seed(seed_dir: Path) -> SeedScan:
    """Find the snapshots in `seed_dir` at a registry revision. Reads only; nothing in `seed_dir` is changed."""
    seed_dir = Path(seed_dir)
    scan = SeedScan()
    by_revision = {entry.revision: entry for entry in CANDIDATES}
    by_repo = {entry.repo: entry for entry in CANDIDATES}

    local_folders = [seed_dir, *_children(seed_dir), *_children(seed_dir / "local")]
    for folder in dict.fromkeys(local_folders):
        commits = _local_commits(folder)
        if commits is None:
            continue
        if len(commits) == 1 and (revision := next(iter(commits))) in by_revision:
            scan.sources.setdefault(by_revision[revision].key, SeedSource(folder, "local_dir"))
        else:
            scan.ignored.append(f"{folder.name}: revision {', '.join(sorted(c[:12] for c in commits))} is not pinned")

    for hub_root in dict.fromkeys([seed_dir / "hub", seed_dir]):
        for repo_dir in _children(hub_root):
            parts = repo_dir.name.split("--")
            if parts[0] != "models" or len(parts) != 3 or f"{parts[1]}/{parts[2]}" not in by_repo:
                continue
            entry = by_repo[f"{parts[1]}/{parts[2]}"]
            snapshots = _children(repo_dir / "snapshots")
            if any(s.name == entry.revision for s in snapshots):
                scan.sources.setdefault(entry.key, SeedSource(repo_dir / "snapshots" / entry.revision, "hub"))
            else:
                scan.ignored.extend(f"{repo_dir.name}: snapshot {s.name[:12]} is not pinned" for s in snapshots)

    scan.vad = _find_vad(seed_dir)
    return scan


def seed_model(source: SeedSource, destination: Path) -> int:
    """Copy a seed snapshot into `destination` as real files (symlinks resolved), keeping what is already there.

    A local_dir seed also brings its `.cache/huggingface` metadata, so huggingface_hub recognises the files. Returns the
    number of files copied.
    """
    copied = 0
    for path in sorted(source.path.rglob("*")):
        relative = path.relative_to(source.path)
        if path.suffix == ".lock" or not path.is_file():
            continue
        target = destination / relative
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)  # follows symlinks
        copied += 1
    return copied


# -- fetching ----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelFetch:
    key: str
    status: str
    detail: str = ""


@dataclass
class FetchReport:
    models: list[ModelFetch] = field(default_factory=list)
    vad: ModelFetch | None = None
    ignored: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return any(m.status == STATUS_FAILED for m in [*self.models, *([self.vad] if self.vad else [])])


def _forget(directory: Path, names: list[str]) -> None:
    """Delete wrong files and their huggingface_hub metadata, so the download fetches them again."""
    for name in names:
        (directory / name).unlink(missing_ok=True)
        (directory / ".cache" / "huggingface" / "download" / f"{name}.metadata").unlink(missing_ok=True)


def fetch_model(entry: ModelEntry, cache_root: Path, hub: Hub, seed: SeedSource | None = None) -> ModelFetch:
    """Make `models/<key>/` a verified snapshot at the registry revision and write the marker. Raises on failure."""
    directory = models_dir(cache_root, entry)
    if is_cached(entry, cache_root):
        return ModelFetch(entry.key, STATUS_CACHED)
    (directory / MARKER).unlink(missing_ok=True)
    files = hub.list_files(entry.repo, entry.revision)
    problems = verify_snapshot(directory, files)
    status, detail = STATUS_VERIFIED, ""
    if problems and seed is not None:
        copied = seed_model(seed, directory)
        _forget(directory, verify_snapshot(directory, files))  # a seeded or earlier file that is wrong
        problems = verify_snapshot(directory, files)
        status, detail = STATUS_SEEDED, f"{copied} files copied from the seed folder"
    if problems:
        directory.mkdir(parents=True, exist_ok=True)
        _forget(directory, problems)
        hub.download(entry.repo, entry.revision, directory)
        problems = verify_snapshot(directory, files)
        status = STATUS_DOWNLOADED
        detail = f"{detail}; " if detail else ""
        detail += f"{len(files)} files checked"
        if problems:
            raise CompareError(DOWNLOAD_FAILED, f"{entry.key}: still wrong after download: {', '.join(problems)}", 1)
    (directory / MARKER).write_text(entry.revision + "\n")
    return ModelFetch(entry.key, status, detail)


def fetch_vad(cache_root: Path, seed_vad: Path | None = None, download: Downloader | None = None) -> ModelFetch:
    directory = vad_dir(cache_root)
    target = directory / PINS.vad_name
    try:
        if target.is_file() and _sha256(target) == PINS.vad_sha256:
            return ModelFetch(PINS.vad_name, STATUS_CACHED)
        if seed_vad is not None:
            directory.mkdir(parents=True, exist_ok=True)
            shutil.copy2(seed_vad, target)
            return ModelFetch(PINS.vad_name, STATUS_SEEDED)
        ensure_vad(directory, download=download, pins=PINS)
    except (ModelDownloadError, OSError) as exc:
        raise CompareError(DOWNLOAD_FAILED, f"{PINS.vad_name}: {exc}", 1) from exc
    return ModelFetch(PINS.vad_name, STATUS_DOWNLOADED)


def fetch_models(
    entries: list[ModelEntry],
    cache_root: Path,
    *,
    hub: Hub | None = None,
    seed_from: Path | None = None,
    vad_download: Downloader | None = None,
) -> FetchReport:
    """Fetch each entry and the VAD file. One failure does not stop the others; `report.failed` says whether any did."""
    hub = hub or default_hub()  # raises, exit 2, when huggingface_hub is not installed
    scan = scan_seed(seed_from) if seed_from is not None else SeedScan()
    report = FetchReport(ignored=scan.ignored)
    for entry in entries:
        try:
            report.models.append(fetch_model(entry, cache_root, hub, scan.sources.get(entry.key)))
        except CompareError as exc:
            report.models.append(ModelFetch(entry.key, STATUS_FAILED, str(exc)))
        except Exception as exc:  # noqa: BLE001 -- a hub or disk error fails this model only; the others go on
            report.models.append(ModelFetch(entry.key, STATUS_FAILED, f"{DOWNLOAD_FAILED}: {entry.key}: {exc}"))
    try:
        report.vad = fetch_vad(cache_root, scan.vad, vad_download)
    except CompareError as exc:
        report.vad = ModelFetch(PINS.vad_name, STATUS_FAILED, str(exc))
    return report
