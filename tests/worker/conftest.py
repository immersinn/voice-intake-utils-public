# SPDX-License-Identifier: AGPL-3.0-or-later
"""Worker tests never reach the Claude API: no credentials, and any Anthropic client that is built anyway points at a
host that does not resolve (the tests use scripted chat models or a mock HTTP transport)."""

from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _no_real_claude_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:  # pyright: ignore[reportUnusedFunction]
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_URL"):
        monkeypatch.setenv(name, "http://anthropic.invalid")
    yield
