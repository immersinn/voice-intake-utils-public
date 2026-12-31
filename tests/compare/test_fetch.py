# SPDX-License-Identifier: AGPL-3.0-or-later
from pathlib import Path
from types import SimpleNamespace

import pytest

from voiceintake.compare import fetch
from voiceintake.compare.errors import DOWNLOAD_FAILED, MODEL_NOT_CACHED, CompareError

from .fetch_fakes import (
    FAKE_PINS,
    FILES,
    FLUID,
    FP32,
    QWEN,
    VAD_BYTES,
    FakeHub,
    make_hub_seed,
    make_local_seed,
    mark,
    remote,
    tree,
    write_snapshot,
    writes,
)

# -- cached_model_dir, cached_vad ------------------------------------------------------------------------


def test_cached_model_dir_refuses_a_missing_snapshot(tmp_path: Path) -> None:
    with pytest.raises(CompareError) as caught:
        fetch.cached_model_dir(FP32, tmp_path)
    assert caught.value.code == MODEL_NOT_CACHED
    assert caught.value.exit_code == 2
    assert "vi compare fetch-models" in caught.value.message


def test_cached_model_dir_refuses_another_revision(tmp_path: Path) -> None:
    mark(FP32, tmp_path, "0" * 40)
    with pytest.raises(CompareError) as caught:
        fetch.cached_model_dir(FP32, tmp_path)
    assert caught.value.code == MODEL_NOT_CACHED
    assert "000000000000" in caught.value.message
    assert not fetch.is_cached(FP32, tmp_path)


def test_cached_model_dir_returns_the_folder_at_the_pinned_revision(tmp_path: Path) -> None:
    mark(FP32, tmp_path)
    assert fetch.cached_model_dir(FP32, tmp_path) == tmp_path / "models" / FP32.key
    assert fetch.is_cached(FP32, tmp_path)


def test_cached_vad(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "PINS", FAKE_PINS)
    with pytest.raises(CompareError) as missing:
        fetch.cached_vad(tmp_path)
    assert missing.value.code == MODEL_NOT_CACHED
    (tmp_path / "vad").mkdir()
    (tmp_path / "vad" / "silero_vad.onnx").write_bytes(b"other")
    with pytest.raises(CompareError):
        fetch.cached_vad(tmp_path)
    (tmp_path / "vad" / "silero_vad.onnx").write_bytes(VAD_BYTES)
    assert fetch.cached_vad(tmp_path) == tmp_path / "vad" / "silero_vad.onnx"


# -- verify and fetch ------------------------------------------------------------------------------------


def test_verify_snapshot_flags_missing_size_and_sha_mismatches(tmp_path: Path) -> None:
    write_snapshot(tmp_path)
    assert fetch.verify_snapshot(tmp_path, remote(FILES)) == []
    (tmp_path / "tokens.txt").unlink()
    (tmp_path / "encoder.onnx").write_bytes(b"short")
    same_size = bytes(len(FILES["encoder.weights"][0]))
    (tmp_path / "encoder.weights").write_bytes(same_size)
    assert fetch.verify_snapshot(tmp_path, remote(FILES)) == ["encoder.onnx", "encoder.weights", "tokens.txt"]


def test_a_complete_folder_is_verified_and_marked_without_download(tmp_path: Path) -> None:
    write_snapshot(fetch.models_dir(tmp_path, FP32))
    hub = FakeHub()
    result = fetch.fetch_model(FP32, tmp_path, hub)
    assert result.status == fetch.STATUS_VERIFIED
    assert hub.downloads == []
    assert fetch.cached_model_dir(FP32, tmp_path)


def test_an_empty_cache_downloads_then_verifies_and_marks(tmp_path: Path) -> None:
    hub = FakeHub()
    result = fetch.fetch_model(FP32, tmp_path, hub)
    assert result.status == fetch.STATUS_DOWNLOADED
    assert hub.downloads == [(FP32.repo, FP32.revision)]
    assert fetch.cached_model_dir(FP32, tmp_path) / "encoder.weights"
    assert (fetch.models_dir(tmp_path, FP32) / fetch.MARKER).read_text().strip() == FP32.revision


def test_a_marked_model_is_not_listed_or_downloaded_again(tmp_path: Path) -> None:
    mark(FP32, tmp_path)
    hub = FakeHub()
    assert fetch.fetch_model(FP32, tmp_path, hub).status == fetch.STATUS_CACHED
    assert hub.listed == [] and hub.downloads == []


def test_a_stale_marker_at_another_revision_is_replaced_by_the_pinned_revision(tmp_path: Path) -> None:
    mark(FP32, tmp_path, "1" * 40)
    hub = FakeHub()
    fetch.fetch_model(FP32, tmp_path, hub)
    assert hub.downloads == [(FP32.repo, FP32.revision)]
    assert fetch.is_cached(FP32, tmp_path)


def test_a_wrong_file_is_deleted_with_its_metadata_and_downloaded_again(tmp_path: Path) -> None:
    directory = fetch.models_dir(tmp_path, FP32)
    write_snapshot(directory)
    (directory / "encoder.weights").write_bytes(bytes(len(FILES["encoder.weights"][0])))  # right size, wrong sha
    meta = directory / ".cache" / "huggingface" / "download" / "encoder.weights.metadata"
    meta.parent.mkdir(parents=True)
    meta.write_text("stale\n")
    seen: list[bool] = []

    class Hub(FakeHub):
        def download(self, repo: str, revision: str, local_dir: Path) -> None:
            seen.append(meta.exists() or (local_dir / "encoder.weights").exists())
            super().download(repo, revision, local_dir)

    fetch.fetch_model(FP32, tmp_path, Hub())
    assert seen == [False]
    assert (directory / "encoder.weights").read_bytes() == FILES["encoder.weights"][0]


def test_a_download_that_leaves_a_wrong_file_fails_and_writes_no_marker(tmp_path: Path) -> None:
    class Broken(FakeHub):
        def download(self, repo: str, revision: str, local_dir: Path) -> None:
            super().download(repo, revision, local_dir)
            (local_dir / "tokens.txt").write_bytes(b"x")

    with pytest.raises(CompareError) as caught:
        fetch.fetch_model(FP32, tmp_path, Broken())
    assert caught.value.code == DOWNLOAD_FAILED
    assert caught.value.exit_code == 1
    assert not fetch.is_cached(FP32, tmp_path)


def test_fetch_models_continues_after_a_failure(tmp_path: Path) -> None:
    hub = FakeHub(fail_repos=frozenset({FP32.repo}))
    report = fetch.fetch_models([FP32, FLUID], tmp_path, hub=hub, vad_download=writes(VAD_BYTES))
    assert [m.status for m in report.models] == [fetch.STATUS_FAILED, fetch.STATUS_DOWNLOADED]
    assert "network down" in report.models[0].detail
    assert report.failed
    assert fetch.is_cached(FLUID, tmp_path) and not fetch.is_cached(FP32, tmp_path)


def test_a_compare_error_from_one_model_is_reported_as_its_failure(tmp_path: Path) -> None:
    class Hub(FakeHub):
        def list_files(self, repo: str, revision: str) -> list[fetch.RemoteFile]:
            raise CompareError(DOWNLOAD_FAILED, "hub says no", 1)

    report = fetch.fetch_models([FP32], tmp_path, hub=Hub())
    assert report.models[0].status == fetch.STATUS_FAILED
    assert "hub says no" in report.models[0].detail


# -- the VAD file ----------------------------------------------------------------------------------------


def test_fetch_vad_downloads_checks_and_then_finds_it_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "PINS", FAKE_PINS)
    calls: list[str] = []

    def download(url: str, dest: Path) -> None:
        calls.append(url)
        dest.write_bytes(VAD_BYTES)

    assert fetch.fetch_vad(tmp_path, None, download).status == fetch.STATUS_DOWNLOADED
    assert fetch.fetch_vad(tmp_path, None, download).status == fetch.STATUS_CACHED
    assert len(calls) == 1
    assert fetch.cached_vad(tmp_path).read_bytes() == VAD_BYTES


def test_fetch_vad_refuses_a_download_with_the_wrong_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "PINS", FAKE_PINS)
    with pytest.raises(CompareError) as caught:
        fetch.fetch_vad(tmp_path, None, writes(b"tampered"))
    assert caught.value.code == DOWNLOAD_FAILED
    assert not (tmp_path / "vad" / "silero_vad.onnx").exists()


def test_fetch_models_reports_a_vad_failure_and_exit_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "PINS", FAKE_PINS)
    report = fetch.fetch_models([], tmp_path, hub=FakeHub(), vad_download=writes(b"bad"))
    assert report.vad is not None and report.vad.status == fetch.STATUS_FAILED
    assert report.failed


def test_fetch_vad_uses_a_seed_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "PINS", FAKE_PINS)
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "silero_vad.onnx").write_bytes(VAD_BYTES)
    assert fetch.fetch_vad(tmp_path / "cache", seed / "silero_vad.onnx", None).status == fetch.STATUS_SEEDED
    assert fetch.cached_vad(tmp_path / "cache").read_bytes() == VAD_BYTES


# -- seeding ---------------------------------------------------------------------------------------------


def test_seeding_from_a_local_dir_layout_copies_real_files_and_metadata(tmp_path: Path) -> None:
    seed = tmp_path / "seed"
    make_local_seed(seed / "local" / "fluid-onnx", FLUID.revision)
    before = tree(seed)
    cache = tmp_path / "cache"
    hub = FakeHub()
    report = fetch.fetch_models([FLUID], cache, hub=hub, seed_from=seed, vad_download=writes(b""))
    assert report.models[0].status == fetch.STATUS_SEEDED
    assert hub.downloads == []
    target = fetch.models_dir(cache, FLUID)
    assert (target / "encoder.weights").read_bytes() == FILES["encoder.weights"][0]
    assert (
        (target / ".cache" / "huggingface" / "download" / "tokens.txt.metadata").read_text().startswith(FLUID.revision)
    )
    assert not list(target.rglob("*.lock"))
    assert fetch.is_cached(FLUID, cache)
    assert tree(seed) == before


def test_seeding_from_a_hub_layout_resolves_symlinks(tmp_path: Path) -> None:
    seed = tmp_path / "seed"
    make_hub_seed(seed, QWEN, QWEN.revision)
    before = tree(seed)
    cache = tmp_path / "cache"
    hub = FakeHub()
    report = fetch.fetch_models([QWEN], cache, hub=hub, seed_from=seed)
    assert report.models[0].status == fetch.STATUS_SEEDED
    assert hub.downloads == []
    target = fetch.models_dir(cache, QWEN)
    assert all(not p.is_symlink() for p in target.rglob("*"))
    assert (target / "encoder.onnx").read_bytes() == FILES["encoder.onnx"][0]
    assert tree(seed) == before


def test_a_seed_at_another_revision_is_ignored_and_reported(tmp_path: Path) -> None:
    seed = tmp_path / "seed"
    make_local_seed(seed / "local" / "old-fluid", "9" * 40)
    make_hub_seed(seed, QWEN, "8" * 40)
    cache = tmp_path / "cache"
    hub = FakeHub()
    report = fetch.fetch_models([FLUID, QWEN], cache, hub=hub, seed_from=seed)
    assert [m.status for m in report.models] == [fetch.STATUS_DOWNLOADED, fetch.STATUS_DOWNLOADED]
    assert any("old-fluid" in note and "999999999999" in note for note in report.ignored)
    assert any("Qwen" in note and "888888888888" in note for note in report.ignored)


def test_a_folder_with_mixed_revisions_is_ignored(tmp_path: Path) -> None:
    seed = tmp_path / "seed"
    make_local_seed(seed / "mixed", FLUID.revision)
    (seed / "mixed" / ".cache" / "huggingface" / "download" / "tokens.txt.metadata").write_text("7" * 40 + "\n")
    scan = fetch.scan_seed(seed)
    assert scan.sources == {}
    assert len(scan.ignored) == 1


def test_a_partial_seed_is_completed_by_downloading(tmp_path: Path) -> None:
    seed = tmp_path / "seed"
    partial = {k: v for k, v in FILES.items() if k != "tokens.txt"}
    make_local_seed(seed / "fluid-onnx", FLUID.revision, partial)
    cache = tmp_path / "cache"
    hub = FakeHub()
    report = fetch.fetch_models([FLUID], cache, hub=hub, seed_from=seed)
    assert report.models[0].status == fetch.STATUS_DOWNLOADED
    assert "copied from the seed folder" in report.models[0].detail
    assert hub.downloads == [(FLUID.repo, FLUID.revision)]
    assert (fetch.models_dir(cache, FLUID) / "tokens.txt").exists()


def test_a_corrupt_seeded_file_is_replaced_by_a_download(tmp_path: Path) -> None:
    seed = tmp_path / "seed"
    make_local_seed(seed / "fluid-onnx", FLUID.revision)
    (seed / "fluid-onnx" / "encoder.weights").write_bytes(bytes(len(FILES["encoder.weights"][0])))
    hub = FakeHub()
    report = fetch.fetch_models([FLUID], tmp_path / "cache", hub=hub, seed_from=seed)
    assert report.models[0].status == fetch.STATUS_DOWNLOADED
    assert (fetch.models_dir(tmp_path / "cache", FLUID) / "encoder.weights").read_bytes() == FILES["encoder.weights"][0]


def test_the_seed_vad_is_accepted_only_with_the_pinned_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "PINS", FAKE_PINS)
    seed = tmp_path / "seed"
    (seed / "a").mkdir(parents=True)
    (seed / "b").mkdir()
    (seed / "a" / "silero_vad.onnx").write_bytes(b"wrong")
    assert fetch.scan_seed(seed).vad is None
    (seed / "b" / "silero_vad.onnx").write_bytes(VAD_BYTES)
    assert fetch.scan_seed(seed).vad == seed / "b" / "silero_vad.onnx"


def test_scan_seed_of_an_empty_or_unreadable_folder(tmp_path: Path) -> None:
    scan = fetch.scan_seed(tmp_path / "missing")
    assert scan.sources == {} and scan.ignored == [] and scan.vad is None


# -- the huggingface_hub seam ----------------------------------------------------------------------------


def test_default_hub_without_the_extra_says_which_image_to_use(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(__import__("sys").modules, "huggingface_hub", None)
    with pytest.raises(CompareError) as caught:
        fetch.default_hub()
    assert caught.value.exit_code == 2
    assert "make compare" in caught.value.message


def test_hub_adapter_lists_lfs_sizes_and_hashes_and_downloads_into_local_dir(tmp_path: Path) -> None:
    calls: dict[str, object] = {}
    siblings = [
        SimpleNamespace(rfilename="big.bin", size=1, lfs=SimpleNamespace(size=500, sha256="ab" * 32)),
        SimpleNamespace(rfilename="config.json", size=7, lfs=None),
    ]

    class Api:
        def model_info(self, repo: str, **kwargs: object) -> SimpleNamespace:
            calls["info"] = (repo, kwargs)
            return SimpleNamespace(siblings=siblings)

    module = SimpleNamespace(HfApi=Api, snapshot_download=lambda **kw: calls.update(download=kw))
    hub = fetch._HuggingFaceHub(module)
    assert hub.list_files("o/r", "rev") == [
        fetch.RemoteFile("big.bin", 500, "ab" * 32),
        fetch.RemoteFile("config.json", 7, None),
    ]
    assert calls["info"] == ("o/r", {"revision": "rev", "files_metadata": True})
    hub.download("o/r", "rev", tmp_path)
    assert calls["download"] == {"repo_id": "o/r", "revision": "rev", "local_dir": str(tmp_path)}


def test_default_hub_wraps_the_imported_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(__import__("sys").modules, "huggingface_hub", SimpleNamespace())
    assert isinstance(fetch.default_hub(), fetch._HuggingFaceHub)
