# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures shared by the compare tests."""

from dataclasses import dataclass
from pathlib import Path

import pytest

from voiceintake.compare.paths import comparisons_root
from voiceintake.config import Settings


@dataclass(frozen=True)
class DataDirs:
    raw: Path
    transcripts: Path
    comparisons: Path


@pytest.fixture
def data_dirs(settings: Settings) -> DataDirs:
    """Empty `raw-data/`, `transcriptions/` and `comparisons/` under the test's tmp dir (the `settings` paths)."""
    raw, transcripts = Path(settings.RAW_DATA_DIR), Path(settings.TRANSCRIPTS_DIR)
    comparisons = comparisons_root(raw)
    for directory in (raw, transcripts, comparisons):
        directory.mkdir(parents=True, exist_ok=True)
    return DataDirs(raw, transcripts, comparisons)
