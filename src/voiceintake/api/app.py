# SPDX-License-Identifier: AGPL-3.0-or-later
"""FastAPI application factory (design D14). Every route lives under `/api`."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from starlette.middleware.trustedhost import TrustedHostMiddleware

from voiceintake import __version__
from voiceintake.api.errors import install_error_handlers
from voiceintake.api.origin import RejectForeignOrigin
from voiceintake.api.routers import categories, recordings, review, system, transcripts, transfers
from voiceintake.config import Settings, get_settings
from voiceintake.db.session import get_engine, get_session_factory
from voiceintake.telemetry import (
    SERVICE_API,
    UntracedRequests,
    init_telemetry,
    instrument_sqlalchemy,
    shutdown_telemetry,
    untraced_request,
)


def _operation_id(route: APIRoute) -> str:
    return route.name


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        init_telemetry(SERVICE_API, settings)
        instrument_sqlalchemy(get_engine(settings.database_url))
        try:
            yield
        finally:
            shutdown_telemetry()

    app = FastAPI(
        title="VoiceIntake API",
        version=__version__,
        lifespan=lifespan,
        generate_unique_id_function=_operation_id,
        # FastAPI's built-in telemetry traces and counts the requests (`http.server.*`) through the global providers
        # that `init_telemetry` sets in the lifespan; it skips the health checks (design D18, ADR-0011).
        telemetry={"exclude": untraced_request},
    )
    app.state.settings = settings
    app.state.session_factory = get_session_factory(settings.database_url)
    app.add_middleware(UntracedRequests)
    # Outermost last: a bad Host is refused (400) before anything else runs (DNS rebinding), then a foreign Origin on
    # a state-changing request (403).
    app.add_middleware(RejectForeignOrigin, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    install_error_handlers(app)
    api = APIRouter(prefix="/api")
    for module in (system, recordings, transcripts, transfers, review, categories):
        api.include_router(module.router)
    app.include_router(api)
    return app


app = create_app()
