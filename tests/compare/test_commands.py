# SPDX-License-Identifier: AGPL-3.0-or-later
import hashlib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from voiceintake.cli import app
from voiceintake.compare import fetch, vad_pin
from voiceintake.compare.registry import REGISTRY
from voiceintake.compare.vad_pin import Pins

from .fetch_fakes import FILES, FakeHub, make_local_seed, mark

runner = CliRunner()
VAD = b"vad"
FAKE_PINS = Pins(vad_sha256=hashlib.sha256(VAD).hexdigest())
FP32 = REGISTRY["parakeet-tdt-0.6b-v3-fp32"]
FLUID = REGISTRY["fluid-speech-pro"]


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "hf"
    monkeypatch.setenv("HF_HOME", str(root))
    monkeypatch.setattr(fetch, "PINS", FAKE_PINS)
    monkeypatch.setattr(vad_pin, "http_download", lambda _url, dest: dest.write_bytes(VAD))
    return root


def test_models_lists_the_registry_and_cache_state(cache: Path) -> None:
    mark(FP32, cache)
    result = runner.invoke(app, ["compare", "models"])
    assert result.exit_code == 0
    lines = {line.split()[0]: line for line in result.stdout.splitlines()}
    assert lines["parakeet-tdt-0.6b-v3-int8"].endswith("baseline")
    assert lines["parakeet-tdt-0.6b-v3-fp32"].endswith("yes")
    assert lines["whisper-large-v3"].endswith("no")
    assert FP32.revision[:12] in lines[FP32.key]
    assert FP32.revision not in result.stdout
    assert "MIT" in lines["whisper-large-v3"]


def test_fetch_models_downloads_the_selected_models_and_the_vad(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "default_hub", lambda: FakeHub())
    result = runner.invoke(app, ["compare", "fetch-models", "--models", f"{FP32.key},{FLUID.key}"])
    assert result.exit_code == 0, result.output
    assert f"{FP32.key}: downloaded" in result.stdout
    assert "silero_vad.onnx: downloaded" in result.stdout
    assert fetch.is_cached(FP32, cache) and fetch.is_cached(FLUID, cache)
    assert not fetch.is_cached(REGISTRY["whisper-large-v3"], cache)
    assert fetch.cached_vad(cache).read_bytes() == VAD


def test_fetch_models_exits_1_when_a_download_fails_and_the_others_go_on(
    cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fetch, "default_hub", lambda: FakeHub(fail_repos=frozenset({FP32.repo})))
    result = runner.invoke(app, ["compare", "fetch-models", "--models", f"{FP32.key},{FLUID.key}"])
    assert result.exit_code == 1
    assert f"{FP32.key}: failed" in result.stdout
    assert f"{FLUID.key}: downloaded" in result.stdout


def test_fetch_models_with_seed_reports_seeded_and_ignored(
    cache: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = tmp_path / "seed"
    make_local_seed(seed / "local" / "fluid-onnx", FLUID.revision)
    make_local_seed(seed / "local" / "stale", "5" * 40)
    monkeypatch.setattr(fetch, "default_hub", lambda: FakeHub())
    result = runner.invoke(app, ["compare", "fetch-models", "--models", FLUID.key, "--seed-from", str(seed)])
    assert result.exit_code == 0, result.output
    assert f"{FLUID.key}: seeded" in result.stdout
    assert "seed: ignored stale" in result.stdout


def test_fetch_models_refuses_a_bad_key_before_any_download(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "default_hub", lambda: pytest.fail("hub must not be used"))
    result = runner.invoke(app, ["compare", "fetch-models", "--models", "nope"])
    assert result.exit_code == 2
    assert result.stderr.startswith("unknown_model:")
    assert "whisper-large-v3" in result.stderr
    assert not cache.exists()


def test_fetch_models_refuses_six_models(cache: Path) -> None:
    keys = ",".join([*REGISTRY, "parakeet-tdt-0.6b-v3-int8"])
    result = runner.invoke(app, ["compare", "fetch-models", "--models", keys])
    assert result.exit_code == 2
    assert result.stderr.startswith("too_many_models:")


def test_fetch_models_refuses_a_missing_seed_folder(cache: Path, tmp_path: Path) -> None:
    result = runner.invoke(app, ["compare", "fetch-models", "--seed-from", str(tmp_path / "nope")])
    assert result.exit_code == 2
    assert result.stderr.startswith("seed_not_found:")


def test_fetch_models_without_the_extra_exits_2(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(__import__("sys").modules, "huggingface_hub", None)
    result = runner.invoke(app, ["compare", "fetch-models"])
    assert result.exit_code == 2
    assert "make compare" in result.stderr


def test_sample_is_registered_in_the_group() -> None:
    result = runner.invoke(app, ["compare", "--help"])
    assert result.exit_code == 0
    for name in ("models", "fetch-models", "sample"):
        assert name in result.stdout


def test_fake_files_are_what_the_other_tests_expect() -> None:
    assert set(FILES) == {"encoder.onnx", "encoder.weights", "tokens.txt"}
