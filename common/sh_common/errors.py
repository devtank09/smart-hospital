"""Error taxonomy (docs/07 §9) and the standard error envelope (docs/08 §3)."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from opentelemetry import trace
from starlette.exceptions import HTTPException as StarletteHTTPException

from sh_common.context import get_correlation_id

log = logging.getLogger(__name__)


class AppError(Exception):
    code = "INTERNAL_ERROR"
    http_status = 500

    def __init__(self, message: str = "", details: list[dict[str, Any]] | None = None,
                 code: str | None = None, http_status: int | None = None) -> None:
        super().__init__(message or self.code)
        self.message = message or self.code
        self.details = details or []
        if code:
            self.code = code
        if http_status:
            self.http_status = http_status


class DependencyTimeout(AppError):
    code, http_status = "DEP_TIMEOUT", 504


class DependencyUnavailable(AppError):
    code, http_status = "DEP_UNAVAILABLE", 503


class DbError(AppError):
    code, http_status = "DB_ERROR", 503


class Conflict(AppError):
    code, http_status = "DB_CONFLICT", 409


class AuthInvalid(AppError):
    code, http_status = "AUTH_INVALID", 401


class Forbidden(AppError):
    code, http_status = "AUTH_FORBIDDEN", 403


class ValidationFailed(AppError):
    code, http_status = "VALIDATION_ERROR", 422


class NotFound(AppError):
    code, http_status = "NOT_FOUND", 404


class PatientDuplicate(AppError):
    code, http_status = "PATIENT_DUPLICATE", 409


class StockInsufficient(AppError):
    code, http_status = "STOCK_INSUFFICIENT", 409


class LlmRateLimit(AppError):
    code, http_status = "LLM_RATE_LIMIT", 503


class LlmTimeout(AppError):
    code, http_status = "LLM_TIMEOUT", 503


class GuardrailBlocked(AppError):
    code, http_status = "GUARDRAIL_BLOCKED", 200


class ApprovalExpired(AppError):
    code, http_status = "APPROVAL_EXPIRED", 409


class ConfigError(AppError):
    code, http_status = "CONFIG_ERROR", 500


def envelope(code: str, message: str, details: list | None = None) -> dict:
    return {"error": {"code": code, "message": message, "correlation_id": get_correlation_id(),
                      "details": details or []}}


def _record(code: str) -> None:
    span = trace.get_current_span()
    if span and span.is_recording():
        span.set_attribute("error.code", code)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        _record(exc.code)
        level = logging.ERROR if exc.http_status >= 500 else logging.INFO
        log.log(level, "request.error", extra={"error_code": exc.code, "status": exc.http_status,
                                               "operation": f"{request.method} {request.url.path}"})
        return JSONResponse(envelope(exc.code, exc.message, exc.details), status_code=exc.http_status)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        _record("VALIDATION_ERROR")
        details = [{"field": ".".join(str(p) for p in e.get("loc", [])[1:]), "issue": e.get("msg")}
                   for e in exc.errors()]
        return JSONResponse(envelope("VALIDATION_ERROR", "Invalid input", details), status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        code = {404: "NOT_FOUND", 401: "AUTH_INVALID", 403: "AUTH_FORBIDDEN", 405: "VALIDATION_ERROR"}.get(
            exc.status_code, "INTERNAL_ERROR")
        return JSONResponse(envelope(code, str(exc.detail)), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        _record("INTERNAL_ERROR")
        log.exception("request.unhandled", extra={"error_code": "INTERNAL_ERROR",
                                                  "operation": f"{request.method} {request.url.path}"})
        return JSONResponse(envelope("INTERNAL_ERROR", "Unexpected error"), status_code=500)
