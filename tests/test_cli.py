# SPDX-License-Identifier: AGPL-3.0-or-later
import json

import pytest
from typer.testing import CliRunner

from voiceintake import __version__
from voiceintake.cli import app
from voiceintake.config import get_settings

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__


def test_config_prints_json_without_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("POSTGRES_PASSWORD", "pw")
    get_settings.cache_clear()
    try:
        result = runner.invoke(app, ["config"])
    finally:
        get_settings.cache_clear()
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["TZ"] == "UTC"
    assert "ANTHROPIC_API_KEY" not in data
    assert "sk-secret" not in result.stdout
