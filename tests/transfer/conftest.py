# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the transfer tests: a fake device directory."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from voiceintake.config import Settings
from voiceintake.db.session import get_session_factory
from voiceintake.telemetry import SERVICE_CLI, init_telemetry, reset_telemetry_for_tests, shutdown_telemetry
from voiceintake.transfer.device import DeviceInfo


@pytest.fixture
def device(tmp_path: Path) -> DeviceInfo:
    root = tmp_path / "mnt" / "IC RECORDER"
    (root / "REC_FILE").mkdir(parents=True)
    return DeviceInfo(root=root, label="IC RECORDER", device_id="TESTDEV")


@pytest.fixture
def factory(db_url: str, session: Session) -> sessionmaker[Session]:
    return get_session_factory(db_url)


@pytest.fixture
def telemetry(settings: Settings) -> Iterator[None]:
    reset_telemetry_for_tests()
    init_telemetry(SERVICE_CLI, settings)
    yield
    shutdown_telemetry()
    reset_telemetry_for_tests()
