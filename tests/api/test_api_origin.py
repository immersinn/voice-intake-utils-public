# SPDX-License-Identifier: AGPL-3.0-or-later
"""Host and Origin validation (security finding F1)."""

import pytest
from fastapi.testclient import TestClient

from voiceintake.api.origin import origin_allowed

HEALTH = "/api/health"
POST = "/api/transfers"


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8080", "127.0.0.1.evil.example"])
def test_bad_host_is_400(client: TestClient, host: str) -> None:
    assert client.get(HEALTH, headers={"Host": host}).status_code == 400


@pytest.mark.parametrize("host", ["127.0.0.1:8080", "localhost:5173", "api:8000", "127.0.0.1:8000", "LOCALHOST"])
def test_allowed_host_with_port_is_ok(client: TestClient, host: str) -> None:
    assert client.get(HEALTH, headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("origin", ["http://evil.example", "https://127.0.0.1.evil.example", "null", "file://", "x"])
def test_cross_origin_post_is_403(client: TestClient, origin: str) -> None:
    r = client.post(POST, headers={"Origin": origin, "Host": "127.0.0.1:8080"})
    assert r.status_code == 403
    assert r.json() == {"code": "forbidden_origin", "message": "cross-origin request refused", "field": None}


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_other_state_changing_methods_are_guarded(client: TestClient, method: str) -> None:
    r = client.request(method, "/api/categories/x", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


@pytest.mark.parametrize(
    ("origin", "host"),
    [
        ("http://127.0.0.1:8080", "127.0.0.1:8080"),
        ("http://localhost:5173", "localhost:5173"),
        ("http://localhost:38080", "localhost:38080"),  # throwaway stack
        ("http://localhost", "localhost:80"),
        ("http://localhost:80", "localhost"),
        ("http://LOCALHOST:8000", "localhost:8000"),
    ],
)
def test_same_origin_post_passes(client: TestClient, origin: str, host: str) -> None:
    r = client.post(POST, headers={"Origin": origin, "Host": host})
    assert r.status_code != 403


@pytest.mark.parametrize(
    ("origin", "host"),
    [
        ("http://localhost:3000", "localhost:8080"),  # another local server
        ("http://localhost:5173", "127.0.0.1:8080"),
        ("http://127.0.0.1:8080", "localhost:8080"),
        ("https://localhost:8080", "localhost:8080"),  # scheme mismatch
        ("https://localhost", "localhost:80"),
        ("http://localhost:8080", "localhost"),
    ],
)
def test_same_host_other_origin_post_is_403(client: TestClient, origin: str, host: str) -> None:
    r = client.post(POST, headers={"Origin": origin, "Host": host})
    assert r.status_code == 403
    assert r.json()["code"] == "forbidden_origin"


def test_wildcard_host_pattern() -> None:
    allowed = frozenset({"*.vi.local"})
    ok = origin_allowed("http://a.vi.local:8080", allowed, scheme="http", host="a.vi.local:8080")
    assert ok
    assert not origin_allowed("http://vi.local:8080", allowed, scheme="http", host="vi.local:8080")
    assert not origin_allowed("http://a.evil.example", allowed, scheme="http", host="a.evil.example")
    assert not origin_allowed("http://a.vi.local:1", allowed, scheme="http", host="a.vi.local:2")


def test_post_without_origin_passes(client: TestClient) -> None:
    assert client.post(POST).status_code != 403


def test_get_with_foreign_origin_passes(client: TestClient) -> None:
    assert client.get(HEALTH, headers={"Origin": "http://evil.example"}).status_code == 200


def test_rejection_logs_only_method_and_path(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING"):
        client.post(POST + "?secret=zzz", headers={"Origin": "http://evil.example"}, content=b"private-body")
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "POST /api/transfers" in text
    assert "zzz" not in text
    assert "private-body" not in text
