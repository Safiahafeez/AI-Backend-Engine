"""Standardised error responses.

Every error returned by the API has the same JSON shape::

    {"error": {"code": "...", "message": "...", "request_id": "...", "details": [...]}}

Internal exception details are logged on the server but never sent to the client.
"""

import logging
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from aiapi.schemas import ErrorResponse

logger = logging.getLogger("aiapi.errors")

_HTTP_CODES = {
    400: "bad_request",
    401: "not_authenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "rate_limited",
}

_DESCRIPTIONS = {
    400: "Bad request",
    401: "Missing or invalid credentials",
    403: "Authenticated but not allowed",
    404: "Resource not found",
    409: "Conflict",
    413: "Payload too large",
    415: "Unsupported media type",
    422: "Validation error",
    429: "Rate limit exceeded",
    502: "AI provider failed",
    503: "AI provider unavailable",
    504: "AI provider timed out",
}


class AppError(Exception):
    """An expected, client-facing error."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: Optional[list[dict[str, Any]]] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers or {}


def error_body(
    code: str, message: str, request_id: str, details: Optional[list[dict[str, Any]]] = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": message, "request_id": request_id}
    if details:
        body["details"] = details
    return {"error": body}


def error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    """Helper to document error responses in OpenAPI / Swagger."""
    return {
        code: {"model": ErrorResponse, "description": _DESCRIPTIONS.get(code, "Error")}
        for code in status_codes
    }


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "unknown")


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        rid = _request_id(request)
        headers = {"X-Request-ID": rid, **exc.headers}
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(exc.code, exc.message, rid, exc.details),
            headers=headers,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        rid = _request_id(request)
        code = _HTTP_CODES.get(exc.status_code, f"http_{exc.status_code}")
        message = exc.detail if isinstance(exc.detail, str) else "Request failed."
        headers = {"X-Request-ID": rid, **(getattr(exc, "headers", None) or {})}
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(code, message, rid),
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        rid = _request_id(request)
        # Only loc/msg/type are exposed - never the submitted input or internal context.
        details = [
            {"loc": [str(part) for part in err.get("loc", [])], "msg": err.get("msg", ""), "type": err.get("type", "")}
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=error_body("validation_error", "Request validation failed.", rid, details),
            headers={"X-Request-ID": rid},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        rid = _request_id(request)
        logger.exception("Unhandled error (request_id=%s)", rid)
        return JSONResponse(
            status_code=500,
            content=error_body("internal_error", "An unexpected error occurred.", rid),
            headers={"X-Request-ID": rid},
        )
