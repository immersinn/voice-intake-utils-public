# SPDX-License-Identifier: AGPL-3.0-or-later
"""API test fixtures: an app per test, with the lifespan (telemetry) running."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from voiceintake.api.app import create_app
from voiceintake.config import Settings
from voiceintake.telemetry import reset_telemetry_for_tests


@pytest.fixture
def client(settings: Settings, migrated_engine: object) -> Iterator[TestClient]:
    reset_telemetry_for_tests()
    with TestClient(create_app(settings)) as c:
        yield c
    reset_telemetry_for_tests()
