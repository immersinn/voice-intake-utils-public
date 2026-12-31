# SPDX-License-Identifier: AGPL-3.0-or-later
"""Helpers for the transfer tests."""

from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from voiceintake.config import Settings
from voiceintake.db.enums import Trigger
from voiceintake.db.models import TransferRun
from voiceintake.transfer.device import DeviceInfo
from voiceintake.transfer.run import run_transfer


def put(device: DeviceInfo, rel: str, content: bytes) -> Path:
    path = device.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def go(device: DeviceInfo, settings: Settings, factory: sessionmaker[Session]) -> TransferRun:
    run = run_transfer(device, trigger=Trigger.cli, settings=settings, session_factory=factory)
    assert run is not None
    return run
