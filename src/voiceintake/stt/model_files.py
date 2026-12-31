# SPDX-License-Identifier: AGPL-3.0-or-later
"""The model baked into the worker image: its pin, the configured identity, and the folder check (design D1, D2).

The pin here must equal `deploy/model-pins.json`, which the image build fetches; a test holds the two together.
"""

from dataclasses import dataclass
from pathlib import Path

from voiceintake.config import Settings
from voiceintake.stt.engine import ModelInfo, ModelMissingError

ENGINE_NAME = "parakeet"
FLUID_REPO = "FluidVoice-Labs/fluid-speech-pro-onnx"
FLUID_REVISION = "fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581"
MODEL_DIR = "/opt/models/fluid-speech-pro"
MARKER = ".complete"  # written last by deploy/fetch-model.py; holds FLUID_REVISION
VAD_NAME = "silero_vad.onnx"
# The seven recognizer files of the pin (design row 36); the folder is complete only when all of them and the VAD exist.
RECOGNIZER_FILES = (
    "encoder-model.onnx",
    "encoder-model.onnx.data",
    "decoder.onnx",
    "decoder.onnx.data",
    "joiner.onnx",
    "joiner.onnx.data",
    "vocab.txt",
)

# Accepted file names per role: the fp32 Parakeet export (comparison only) and the Fluid build name them differently.
ENCODER_NAMES = ("encoder.onnx", "encoder-model.onnx")
DECODER_NAMES = ("decoder.onnx",)
JOINER_NAMES = ("joiner.onnx",)
TOKENS_NAMES = ("tokens.txt", "vocab.txt")
# The weights file that must sit next to each encoder graph.
ENCODER_WEIGHTS = {"encoder.onnx": "encoder.weights", "encoder-model.onnx": "encoder-model.onnx.data"}
# In the Fluid layout the decoder and joiner graphs have external weights too (design row 36).
FLUID_ENCODER = "encoder-model.onnx"


@dataclass(frozen=True)
class ModelPaths:
    encoder: Path
    decoder: Path
    joiner: Path
    tokens: Path
    vad: Path


def pinned_info() -> ModelInfo:
    """The identity a transcript made by the baked model records (`model_version` = `rev:` + 16 hex of the commit)."""
    return ModelInfo(ENGINE_NAME, FLUID_REPO, "rev:" + FLUID_REVISION[:16])


def configured_identity(settings: Settings) -> ModelInfo:
    """The configured model identity, without loading a model: the one helper the worker, CLI and API share (D2).

    `STT_ENGINE=fake` reads the fixture file's identity; anything else is the baked pin, whatever `STT_MODEL` says (a
    worker with another `STT_MODEL` refuses to transcribe with `config_error`: no transcript of another model exists).
    """
    if settings.STT_ENGINE == "fake":
        from voiceintake.stt.fake import load_fixtures

        fixtures = load_fixtures(settings.FAKE_FIXTURES)
        return ModelInfo("fake", fixtures.model_name, fixtures.model_version)
    return pinned_info()


def _find(model_dir: Path, names: tuple[str, ...]) -> Path:
    for name in names:
        if (model_dir / name).is_file():
            return model_dir / name
    raise ModelMissingError(f"none of {', '.join(names)} in {model_dir}")


def _require(model_dir: Path, name: str) -> None:
    if not (model_dir / name).is_file():
        raise ModelMissingError(f"{name} is missing in {model_dir}")


def find_model_files(model_dir: Path) -> ModelPaths:
    """Locate the transducer files in `model_dir`; raise `ModelMissingError` naming what is missing.

    The encoder's weights file must be there, and in the Fluid layout the decoder's and joiner's too. The `vad` path is
    `model_dir / silero_vad.onnx` and is not checked here (the comparison keeps its VAD elsewhere).
    """
    encoder = _find(model_dir, ENCODER_NAMES)
    _require(model_dir, ENCODER_WEIGHTS[encoder.name])
    decoder = _find(model_dir, DECODER_NAMES)
    joiner = _find(model_dir, JOINER_NAMES)
    if encoder.name == FLUID_ENCODER:
        _require(model_dir, decoder.name + ".data")
        _require(model_dir, joiner.name + ".data")
    return ModelPaths(encoder, decoder, joiner, _find(model_dir, TOKENS_NAMES), model_dir / VAD_NAME)


def resolve_model(model_dir: Path = Path(MODEL_DIR)) -> ModelPaths:
    """The baked model's paths, or `ModelMissingError`: the folder, seven files, the VAD and a marker for this commit.

    Nothing is hashed here; the image build checked every file against `deploy/model-pins.json` (design D1).
    """
    model_dir = Path(model_dir)
    if not model_dir.is_dir():
        raise ModelMissingError(f"model folder {model_dir} is missing")
    for name in (*RECOGNIZER_FILES, VAD_NAME):
        _require(model_dir, name)
    try:
        marker = (model_dir / MARKER).read_text().strip()
    except OSError:
        raise ModelMissingError(f"{MARKER} is missing in {model_dir}") from None
    if marker != FLUID_REVISION:
        raise ModelMissingError(f"{model_dir} is marked for commit {marker[:12]!r}, not {FLUID_REVISION[:12]}")
    return find_model_files(model_dir)
