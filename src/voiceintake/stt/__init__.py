# SPDX-License-Identifier: AGPL-3.0-or-later
"""Speech-to-text: engine interface, Parakeet engine, the baked model folder and transcript writers."""

from pathlib import Path

from voiceintake.config import Settings
from voiceintake.stt.engine import SttEngine


def create_engine(settings: Settings, *, model_dir: Path | None = None) -> SttEngine:
    """Build the configured engine from the model folder baked into the worker image.

    Raises `ValueError` for an engine or model this image does not ship (the worker records `config_error`), and
    `ModelMissingError` when the folder is missing, incomplete or for another commit.
    """
    if settings.STT_ENGINE == "fake":  # Settings has already checked VI_ALLOW_FAKES
        from voiceintake.stt.fake import FixtureEngine, load_fixtures

        return FixtureEngine(load_fixtures(settings.FAKE_FIXTURES))
    if settings.STT_ENGINE != "parakeet":
        raise ValueError(f"unknown STT_ENGINE {settings.STT_ENGINE!r}")
    from voiceintake.stt.model_files import FLUID_REPO, MODEL_DIR, pinned_info, resolve_model
    from voiceintake.stt.parakeet import ParakeetEngine

    if settings.STT_MODEL != FLUID_REPO:
        raise ValueError(f"STT_MODEL {settings.STT_MODEL!r} is not shipped in this image; set it to {FLUID_REPO}")
    paths = resolve_model(model_dir or Path(MODEL_DIR))
    return ParakeetEngine(paths, threads=settings.STT_THREADS, chunk_max_s=settings.STT_CHUNK_MAX_S, info=pinned_info())
