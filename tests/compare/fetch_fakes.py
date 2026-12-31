# SPDX-License-Identifier: AGPL-3.0-or-later
import hashlib
from pathlib import Path

from voiceintake.compare import fetch
from voiceintake.compare.registry import REGISTRY, ModelEntry
from voiceintake.compare.vad_pin import Downloader, Pins

VAD_BYTES = b"fake silero"
FAKE_PINS = Pins(vad_sha256=hashlib.sha256(VAD_BYTES).hexdigest())

FLUID = REGISTRY["fluid-speech-pro"]
FP32 = REGISTRY["parakeet-tdt-0.6b-v3-fp32"]
QWEN = REGISTRY["qwen3-asr-1.7b"]

# name -> (content, is_lfs)
FILES: dict[str, tuple[bytes, bool]] = {
    "encoder.onnx": (b"graph" * 10, False),
    "encoder.weights": (b"weights" * 100, True),
    "tokens.txt": (b"tok", False),
}


def remote(files: dict[str, tuple[bytes, bool]]) -> list[fetch.RemoteFile]:
    return [
        fetch.RemoteFile(name, len(data), hashlib.sha256(data).hexdigest() if lfs else None)
        for name, (data, lfs) in files.items()
    ]


class FakeHub:
    def __init__(self, files: dict[str, tuple[bytes, bool]] = FILES, fail_repos: frozenset[str] = frozenset()) -> None:
        self.files = files
        self.fail_repos = fail_repos
        self.downloads: list[tuple[str, str]] = []
        self.listed: list[tuple[str, str]] = []

    def list_files(self, repo: str, revision: str) -> list[fetch.RemoteFile]:
        self.listed.append((repo, revision))
        return remote(self.files)

    def download(self, repo: str, revision: str, local_dir: Path) -> None:
        self.downloads.append((repo, revision))
        if repo in self.fail_repos:
            raise OSError("network down")
        for name, (data, _) in self.files.items():
            (local_dir / name).write_bytes(data)


def write_snapshot(directory: Path, files: dict[str, tuple[bytes, bool]] = FILES) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, (data, _) in files.items():
        (directory / name).write_bytes(data)


def tree(root: Path) -> dict[str, bytes | str]:
    out: dict[str, bytes | str] = {}
    for path in sorted(root.rglob("*")):
        key = str(path.relative_to(root))
        out[key] = "link" if path.is_symlink() else ("dir" if path.is_dir() else path.read_bytes())
    return out


def mark(entry: ModelEntry, cache: Path, revision: str | None = None) -> None:
    directory = fetch.models_dir(cache, entry)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / fetch.MARKER).write_text((revision or entry.revision) + "\n")


def make_local_seed(folder: Path, revision: str, files: dict[str, tuple[bytes, bool]] = FILES) -> None:
    write_snapshot(folder, files)
    meta = folder / ".cache" / "huggingface" / "download"
    meta.mkdir(parents=True)
    for name in files:
        (meta / f"{name}.metadata").write_text(f"{revision}\netag\n123.0\n")
    (meta / "encoder.weights.lock").write_text("")


def make_hub_seed(root: Path, entry: ModelEntry, revision: str, files: dict[str, tuple[bytes, bool]] = FILES) -> None:
    repo = root / "hub" / f"models--{entry.repo.replace('/', '--')}"
    (repo / "blobs").mkdir(parents=True, exist_ok=True)
    snapshot = repo / "snapshots" / revision
    snapshot.mkdir(parents=True)
    for index, (name, (data, _)) in enumerate(files.items()):
        (repo / "blobs" / f"blob{index}").write_bytes(data)
        (snapshot / name).symlink_to(f"../../blobs/blob{index}")


def writes(data: bytes) -> Downloader:
    """A downloader that writes `data` to the destination."""

    def download(_url: str, dest: Path) -> None:
        dest.write_bytes(data)

    return download
