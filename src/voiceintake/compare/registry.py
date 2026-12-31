# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pinned model registry of the comparison (design D2, D5; spec "Comparison model set").

Fixed lists and limits are constants here, not settings. Importing this module needs no `compare` extra.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import metadata
from types import MappingProxyType

from voiceintake.compare import sample
from voiceintake.compare.engines.factory import LIB_GRANITE, LIB_QWEN, LIB_SHERPA, LIB_WHISPER, max_cut_seconds
from voiceintake.compare.errors import TOO_MANY_MODELS, UNKNOWN_MODEL, CompareError

MAX_CANDIDATES = 5
BASELINE_KEY = "parakeet-tdt-0.6b-v3-int8"
FP32_KEY = "parakeet-tdt-0.6b-v3-fp32"  # the baseline's fp32 twin; the metrics' quantization block pairs the two
FAMILY_PARAKEET = "parakeet"

# The distribution names whose versions the run manifest records per library.
LIBRARY_PACKAGES: dict[str, tuple[str, ...]] = {
    LIB_SHERPA: ("sherpa-onnx", "onnxruntime"),
    LIB_WHISPER: ("faster-whisper", "ctranslate2"),
    LIB_QWEN: ("transformers", "torch", "torchaudio", "accelerate", "tokenizers"),
    LIB_GRANITE: ("transformers", "torch", "torchaudio", "accelerate", "tokenizers"),
}


@dataclass(frozen=True)
class ModelEntry:
    """A candidate model: where its pinned snapshot lives, which engine runs it and how it decodes."""

    key: str
    family: str
    repo: str
    revision: str  # the full 40-hex commit
    licence: str
    library: str  # a factory library id
    packages: tuple[str, ...]
    decoding: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))
    max_cut_s: float = 0.0


@dataclass(frozen=True)
class BaselineEntry:
    """The production model whose existing transcripts are the baseline. Never run and never fetched."""

    key: str
    family: str
    repo: str
    licence: str
    model_name: str
    model_version: str
    engine: str


def _candidate(
    key: str,
    family: str,
    repo: str,
    revision: str,
    licence: str,
    library: str,
    decoding: Mapping[str, object] | None = None,
) -> ModelEntry:
    return ModelEntry(
        key=key,
        family=family,
        repo=repo,
        revision=revision,
        licence=licence,
        library=library,
        packages=LIBRARY_PACKAGES[library],
        decoding=MappingProxyType(dict(decoding or {})),
        max_cut_s=max_cut_seconds(library),
    )


_WHISPER_DECODING = {
    "language": "en",
    "beam_size": 5,
    "temperature": 0,
    "condition_on_previous_text": False,
    "vad_filter": False,
    "word_timestamps": True,
}

CANDIDATES: tuple[ModelEntry, ...] = (
    _candidate(
        FP32_KEY,
        FAMILY_PARAKEET,
        "csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3",
        "5fcc0122fe87e8365e339e467af90c67b746218f",
        "CC-BY-4.0",
        LIB_SHERPA,
    ),
    _candidate(
        "whisper-large-v3",
        "whisper",
        "Systran/faster-whisper-large-v3",
        "edaa852ec7e145841d8ffdb056a99866b5f0a478",
        "MIT",
        LIB_WHISPER,
        _WHISPER_DECODING,
    ),
    _candidate(
        "qwen3-asr-1.7b",
        "qwen3-asr",
        "Qwen/Qwen3-ASR-1.7B-hf",
        "bcd2b5b7f32b480ab5790554cfa8347f246a14f3",
        "Apache-2.0",
        LIB_QWEN,
        {"language": "English"},
    ),
    _candidate(
        "granite-speech-5.0-2b",
        "granite",
        "ibm-granite/granite-speech-5.0-2b",
        "ec49ca6b1a5e7e9176127e09cb303ab78cbacdf7",
        "Apache-2.0",
        LIB_GRANITE,
        {"num_beams": 1},
    ),
    _candidate(
        "fluid-speech-pro",
        FAMILY_PARAKEET,
        "FluidVoice-Labs/fluid-speech-pro-onnx",
        "fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581",
        "CC-BY-4.0",
        LIB_SHERPA,
    ),
)
DEFAULT_SET: tuple[str, ...] = tuple(entry.key for entry in CANDIDATES)
REGISTRY: dict[str, ModelEntry] = {entry.key: entry for entry in CANDIDATES}


def baseline_entry() -> BaselineEntry:
    name, version = sample.baseline_identity()
    return BaselineEntry(
        key=BASELINE_KEY,
        family=FAMILY_PARAKEET,
        repo=name,
        licence="CC-BY-4.0",
        model_name=name,
        model_version=version,
        engine=sample.BASELINE_ENGINE,
    )


def select_models(keys: list[str] | None) -> list[ModelEntry]:
    """The candidates for `--models` (None: the default set), duplicates removed, in the order given.

    Raises `CompareError` (exit 2): `too_many_models` for more than five distinct names, `unknown_model` (listing the
    valid keys) for a key outside the registry, including the baseline's.
    """
    if keys is None:
        return [REGISTRY[key] for key in DEFAULT_SET]
    distinct = list(dict.fromkeys(keys))
    if len(distinct) > MAX_CANDIDATES:
        raise CompareError(TOO_MANY_MODELS, f"at most {MAX_CANDIDATES} candidates besides the baseline")
    valid = ", ".join(REGISTRY)
    selected: list[ModelEntry] = []
    for key in distinct:
        if key == BASELINE_KEY:
            raise CompareError(UNKNOWN_MODEL, f"{key!r} is the baseline, not a candidate; valid keys: {valid}")
        entry = REGISTRY.get(key)
        if entry is None:
            raise CompareError(UNKNOWN_MODEL, f"unknown model {key!r}; valid keys: {valid}")
        selected.append(entry)
    return selected


def parse_models_option(value: str | None) -> list[str] | None:
    """`--models K1,K2` to a key list; None when the option is absent. An empty value is treated as absent."""
    if value is None:
        return None
    keys = [part.strip() for part in value.split(",") if part.strip()]
    return keys or None


def library_versions(entry: ModelEntry) -> dict[str, str | None]:
    """The installed version of each package the entry's library records; None for a package that is not installed."""
    versions: dict[str, str | None] = {}
    for package in entry.packages:
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = None
    return versions
