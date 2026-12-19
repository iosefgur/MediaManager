"""Errors: every non-2xx answer is `{code, message, details?}`."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.core.db import sqlstate

log = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str = "",
        details: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message or code.replace("_", " ")
        self.details = details
        self.headers = headers


def _body(code: str, message: str, details: dict | None = None) -> dict:
    body: dict = {"code": code, "message": message}
    if details:
        body["details"] = details
    return body


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            _body(exc.code, exc.message, exc.details), exc.status, headers=exc.headers
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Only where and what kind of problem: the input itself may be a password.
        fields = [
            {"field": ".".join(str(p) for p in e["loc"][1:]), "problem": e["type"]}
            for e in exc.errors()
        ]
        return JSONResponse(
            _body("validation_failed", "the request is not valid", {"fields": fields}), 422
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "validation_failed"
        return JSONResponse(_body(code, str(exc.detail)), exc.status_code)

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        state = sqlstate(exc)
        if state is not None and state.startswith("40"):
            # Cancelled by the database (deadlock 40P01, serialization failure 40001) after the routes
            # tried again: not an outage. Only the code is logged: no parameters, no names.
            log.warning("transaction cancelled by the database (SQLSTATE %s)", state)
            return JSONResponse(_body("unavailable", "the database is busy, try again"), 503)
        if isinstance(exc, OperationalError | InterfaceError | ConnectionError) or (
            isinstance(exc, DBAPIError) and exc.connection_invalidated
        ):
            log.warning("database unavailable (%s)", type(exc).__name__)
            return JSONResponse(_body("unavailable", "the database is not available"), 503)
        log.error("unhandled error: %s", type(exc).__name__)  # no message: could hold a path
        return JSONResponse(_body("internal_error", "internal error"), 500)
