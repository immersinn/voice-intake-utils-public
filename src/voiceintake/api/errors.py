# SPDX-License-Identifier: AGPL-3.0-or-later
"""Error body `{code, message, field}` for every non-2xx response (design D18, error model)."""

from typing import cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from opentelemetry import trace
from pydantic import BaseModel
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from voiceintake.db.enums import ErrorCode
from voiceintake.tagging.categories import CategoryError
from voiceintake.telemetry import record_error

_LOC_PREFIXES = frozenset({"body", "query", "path", "header", "cookie"})


class ErrorBody(BaseModel):
    code: str
    message: str
    field: str | None = None


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field = field


def not_found(what: str) -> ApiError:
    return ApiError(404, ErrorCode.not_found.value, f"{what} not found")


def _respond(status: int, code: str, message: str, field: str | None = None) -> JSONResponse:
    return JSONResponse(status_code=status, content=ErrorBody(code=code, message=message, field=field).model_dump())


async def _api_error(_: Request, exc: Exception) -> JSONResponse:
    exc = cast(ApiError, exc)
    return _respond(exc.status, exc.code, exc.message, exc.field)


_CATEGORY_STATUS = {ErrorCode.not_found.value: 404, ErrorCode.stale_version.value: 409}


async def _category_error(_: Request, exc: Exception) -> JSONResponse:
    """A rejected category change: 404 and 409 for the two lookups and conflicts, else 422 with the field."""
    exc = cast(CategoryError, exc)
    return _respond(_CATEGORY_STATUS.get(exc.code, 422), exc.code, exc.message, exc.field)


async def _http_error(_: Request, exc: Exception) -> JSONResponse:
    exc = cast(StarletteHTTPException, exc)
    code = ErrorCode.not_found.value if exc.status_code == 404 else "http_error"
    return _respond(exc.status_code, code, str(exc.detail))


def _field(loc: tuple[object, ...]) -> str | None:
    rest = (
        [str(p) for p in loc if str(p) not in _LOC_PREFIXES]
        if loc and str(loc[0]) in _LOC_PREFIXES
        else list(map(str, loc))
    )
    return rest[0] if rest else None


async def _validation_error(_: Request, exc: Exception) -> JSONResponse:
    exc = cast(RequestValidationError, exc)
    errors = exc.errors()
    if not errors:  # pragma: no cover -- FastAPI always reports at least one error; defensive
        return _respond(422, ErrorCode.validation_error.value, "invalid request", None)
    first = errors[0]
    return _respond(422, ErrorCode.validation_error.value, str(first["msg"]), _field(tuple(first["loc"])))


async def _db_error(_: Request, exc: Exception) -> JSONResponse:
    exc = cast(SQLAlchemyError, exc)
    # Only the type goes on the span: a driver error's text carries the failed statement and its bound parameters,
    # which can be a review note (design D18: the note never reaches logs, spans or metrics).
    span = trace.get_current_span()
    record_error(span, ErrorCode.db_error.value)
    span.add_event("exception", {"exception.type": type(exc).__name__})
    unavailable = isinstance(exc, OperationalError | InterfaceError) or getattr(exc, "connection_invalidated", False)
    if unavailable:
        return _respond(503, ErrorCode.db_error.value, "database unavailable")
    return _respond(500, ErrorCode.db_error.value, "database error")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(CategoryError, _category_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(SQLAlchemyError, _db_error)
