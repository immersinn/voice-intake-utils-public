# SPDX-License-Identifier: AGPL-3.0-or-later
"""The baked model folder, the identity helpers and `create_engine` (design D1, D2, rows 12, 13, 21, 36)."""

import json
from pathlib import Path

import pytest

from voiceintake.config import Settings
from voiceintake.stt import create_engine, model_files, parakeet
from voiceintake.stt.engine import ModelInfo, ModelMissingError
from voiceintake.stt.fake import FixtureEngine
from voiceintake.stt.model_files import (
    FLUID_REPO,
    FLUID_REVISION,
    MARKER,
    RECOGNIZER_FILES,
    VAD_NAME,
    configured_identity,
    pinned_info,
    resolve_model,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
OLD_MODEL = "nvidia/parakeet-tdt-0.6b-v3"


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def make_folder(root: Path, *, skip: str | None = None, marker: str | None = FLUID_REVISION) -> Path:
    folder = root / "fluid-speech-pro"
    folder.mkdir()
    for name in (*RECOGNIZER_FILES, VAD_NAME):
        if name != skip:
            (folder / name).write_bytes(b"")
    if marker is not None:
        (folder / MARKER).write_text(marker + "\n")
    return folder


def test_default_identity_is_fluid() -> None:
    assert pinned_info() == ModelInfo("parakeet", "FluidVoice-Labs/fluid-speech-pro-onnx", "rev:fa588e9f87f1b9ad")
    assert configured_identity(settings()) == pinned_info()
    assert settings().STT_MODEL == FLUID_REPO


def test_configured_identity_for_parakeet_ignores_stt_model() -> None:
    assert configured_identity(settings(STT_MODEL=OLD_MODEL)) == pinned_info()


def test_configured_identity_for_fake_reads_the_fixture_identity(tmp_path: Path) -> None:
    plain = tmp_path / "plain.json"
    plain.write_text(json.dumps({"recordings": {}}))
    named = tmp_path / "named.json"
    named.write_text(json.dumps({"recordings": {}, "model_name": "fake-b", "model_version": "7"}))
    base = {"STT_ENGINE": "fake", "VI_ALLOW_FAKES": True}
    assert configured_identity(settings(**base, FAKE_FIXTURES=str(plain))) == ModelInfo("fake", "fake", "0")
    assert configured_identity(settings(**base, FAKE_FIXTURES=str(named))) == ModelInfo("fake", "fake-b", "7")
    assert configured_identity(settings(**base)) == ModelInfo("fake", "fake", "0")


def test_fixture_engine_info_uses_the_fixture_identity(tmp_path: Path) -> None:
    named = tmp_path / "named.json"
    named.write_text(json.dumps({"recordings": {}, "model_name": "fake-b", "model_version": "7"}))
    engine = create_engine(settings(STT_ENGINE="fake", VI_ALLOW_FAKES=True, FAKE_FIXTURES=str(named)))
    assert isinstance(engine, FixtureEngine)
    assert engine.info == ModelInfo("fake", "fake-b", "7")


def test_the_code_pin_agrees_with_deploy_model_pins_json() -> None:
    pins = json.loads((REPO_ROOT / "deploy" / "model-pins.json").read_text())
    assert pins["repo"] == FLUID_REPO
    assert pins["revision"] == FLUID_REVISION
    assert [f["name"] for f in pins["files"]] == list(RECOGNIZER_FILES)
    assert pins["vad"]["name"] == VAD_NAME


def test_resolve_model_returns_the_paths(tmp_path: Path) -> None:
    folder = make_folder(tmp_path)
    paths = resolve_model(folder)
    assert paths.encoder == folder / "encoder-model.onnx"
    assert paths.decoder == folder / "decoder.onnx"
    assert paths.joiner == folder / "joiner.onnx"
    assert paths.tokens == folder / "vocab.txt"
    assert paths.vad == folder / VAD_NAME


@pytest.mark.parametrize("missing", [*RECOGNIZER_FILES, VAD_NAME])
def test_resolve_model_needs_every_file(tmp_path: Path, missing: str) -> None:
    with pytest.raises(ModelMissingError, match=missing):
        resolve_model(make_folder(tmp_path, skip=missing))


def test_resolve_model_refuses_a_marker_for_another_commit(tmp_path: Path) -> None:
    with pytest.raises(ModelMissingError, match="not fa588e9f87f1"):
        resolve_model(make_folder(tmp_path, marker="0" * 40))


def test_resolve_model_refuses_a_folder_without_a_marker(tmp_path: Path) -> None:
    with pytest.raises(ModelMissingError, match=MARKER):
        resolve_model(make_folder(tmp_path, marker=None))


def test_resolve_model_refuses_a_missing_folder(tmp_path: Path) -> None:
    with pytest.raises(ModelMissingError, match="missing"):
        resolve_model(tmp_path / "nope")


def test_the_default_model_dir_is_the_image_path() -> None:
    assert model_files.MODEL_DIR == "/opt/models/fluid-speech-pro"
    with pytest.raises(ModelMissingError):  # no such folder on a development machine
        resolve_model()


def test_create_engine_builds_the_parakeet_engine_from_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(parakeet, "SherpaVad", lambda *_: object())
    monkeypatch.setattr(parakeet, "SherpaRecognizer", lambda *_: object())
    engine = create_engine(settings(STT_THREADS=3), model_dir=make_folder(tmp_path))
    assert engine.info == pinned_info()


def test_create_engine_raises_model_missing_without_the_folder(tmp_path: Path) -> None:
    with pytest.raises(ModelMissingError):
        create_engine(settings(), model_dir=tmp_path / "nope")


def test_create_engine_refuses_the_old_model_name_and_unknown_engines(tmp_path: Path) -> None:
    folder = make_folder(tmp_path)
    with pytest.raises(ValueError, match=OLD_MODEL):
        create_engine(settings(STT_MODEL=OLD_MODEL), model_dir=folder)
    with pytest.raises(ValueError, match="unknown STT_ENGINE"):
        create_engine(settings(STT_ENGINE="whisper"), model_dir=folder)


def test_settings_accept_the_old_model_value_from_an_old_env_file(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(f"STT_MODEL={OLD_MODEL}\nMODEL_CACHE_DIR=model-cache\n")
    assert Settings(_env_file=env).STT_MODEL == OLD_MODEL  # pyright: ignore[reportCallIssue]


def test_env_example_names_the_new_model() -> None:
    lines = (REPO_ROOT / ".env.example").read_text().splitlines()
    assert f"STT_MODEL={FLUID_REPO}" in lines
    assert not any(line.startswith("MODEL_CACHE_DIR") for line in lines)
