# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cross-origin guard for state-changing requests (security finding F1; Host validation is `TrustedHostMiddleware`)."""

import logging
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from voiceintake.api.errors import ErrorBody

log = logging.getLogger(__name__)

STATE_CHANGING = frozenset({"POST", "PUT", "PATCH", "DELETE"})


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _hostname_allowed(hostname: str, allowed_hosts: frozenset[str]) -> bool:
    """Exact match, `*`, or a `*.domain` pattern (hostname ends with `.domain`), as `TrustedHostMiddleware` does."""
    return (
        "*" in allowed_hosts
        or hostname in allowed_hosts
        or any(h.startswith("*.") and hostname.endswith(h[1:]) for h in allowed_hosts)
    )


def _endpoint(url: str, scheme: str) -> tuple[str, int] | None:
    """(hostname, port) of a URL or `host[:port]` string, the port defaulted from `scheme`; None when malformed."""
    try:
        parts = urlsplit(url if "//" in url else f"//{url}")
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if hostname is None:
        return None
    return hostname, port if port is not None else _DEFAULT_PORTS[scheme]


def origin_allowed(origin: str, allowed_hosts: frozenset[str], *, scheme: str, host: str | None) -> bool:
    """True for a same-origin `Origin`: scheme, hostname and port equal the request's own (`scheme`, `Host` header).

    The hostname must also be allowed. `null` and malformed origins are not.
    """
    try:
        origin_scheme = urlsplit(origin).scheme
    except ValueError:
        return False
    if origin_scheme not in _DEFAULT_PORTS or scheme not in _DEFAULT_PORTS or origin_scheme != scheme or not host:
        return False
    theirs = _endpoint(origin, origin_scheme)
    ours = _endpoint(host, scheme)
    return theirs is not None and theirs == ours and _hostname_allowed(theirs[0], allowed_hosts)


class RejectForeignOrigin:
    """ASGI middleware: a POST/PUT/PATCH/DELETE carrying an `Origin` that is not the request's own origin gets 403.

    The request's own origin is its scheme and `Host` header (Caddy and the Vite dev proxy pass the
    browser's `Host` on).
    A request without `Origin` (curl, the CLI, server-side callers) passes: only browsers send it, and they always do
    on a cross-site state-changing request. Only the method and path are logged.
    """

    def __init__(self, app: ASGIApp, allowed_hosts: list[str]) -> None:
        self.app = app
        self.allowed = frozenset(h.lower() for h in allowed_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] in STATE_CHANGING:
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            if origin is not None and not origin_allowed(
                origin, self.allowed, scheme=scope.get("scheme", "http"), host=headers.get("host")
            ):
                log.warning("rejected cross-origin %s %s", scope["method"], scope["path"])
                body = ErrorBody(code="forbidden_origin", message="cross-origin request refused").model_dump_json()
                await send(
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body.encode()})
                return
        await self.app(scope, receive, send)
