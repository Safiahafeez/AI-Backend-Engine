"""Application factory.

Run with:  uvicorn aiapi.main:app --reload
The module-level ``app`` is created lazily so importing ``create_app`` in tests has no side effects.
"""

import logging
import re
import time
from typing import Optional
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from aiapi import __version__, repo
from aiapi.config import Settings
from aiapi.errors import error_body, register_error_handlers
from aiapi.providers import build_provider
from aiapi.routers import api_router
from aiapi.security import RateLimiter, client_identity

logger = logging.getLogger("aiapi")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{8,64}$")

DESCRIPTION = """
Document-grounded AI backend: upload documents, ask questions, stream answers, generate reports.

**Authentication** - send `X-API-Key: <key>` or `Authorization: Bearer <jwt>`.
Get a JWT from `POST /v1/auth/token` (click **Authorize** above).

**Roles** - `reader` (read only) < `editor` (create / delete) < `admin` (cleanup).

**Errors** - always `{"error": {"code", "message", "request_id", "details?"}}`; the same id is sent in
the `X-Request-ID` response header.
"""

TAGS = [
    {"name": "Health", "description": "Liveness and readiness probes"},
    {"name": "Authentication", "description": "API key -> JWT"},
    {"name": "Questions", "description": "Ask, stream and manage question history"},
    {"name": "Documents", "description": "Secure document upload"},
    {"name": "Reports & Jobs", "description": "Background report generation with idempotency"},
    {"name": "Admin", "description": "Maintenance operations (admin only)"},
]


def _configure_logging() -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or Settings()
    _configure_logging()

    engine = repo.build_engine(settings.database_url)
    repo.init_db(engine)

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=DESCRIPTION,
        openapi_tags=TAGS,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.provider = build_provider(settings)
    app.state.limiter = RateLimiter(settings.rate_limit_requests, settings.rate_limit_window_seconds)

    register_error_handlers(app)

    # NOTE: middleware added later wraps the earlier ones, so request-id is the outermost layer.
    @app.middleware("http")
    async def rate_limit_middleware(request: Request, call_next):
        if not settings.rate_limit_enabled or not request.url.path.startswith("/v1"):
            return await call_next(request)

        identity = client_identity(
            request.headers.get("authorization"),
            request.headers.get("x-api-key"),
            request.client.host if request.client else "unknown",
        )
        result = app.state.limiter.check(identity)
        rate_headers = {
            "X-RateLimit-Limit": str(result.limit),
            "X-RateLimit-Remaining": str(result.remaining),
        }
        if not result.allowed:
            rid = getattr(request.state, "request_id", "unknown")
            return JSONResponse(
                status_code=429,
                content=error_body(
                    "rate_limited", "Too many requests. Please slow down and retry later.", rid
                ),
                headers={**rate_headers, "Retry-After": str(result.retry_after)},
            )
        response = await call_next(request)
        response.headers.update(rate_headers)
        return response

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if REQUEST_ID_RE.fullmatch(incoming) else uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("Unhandled error (request_id=%s)", request_id)
            response = JSONResponse(
                status_code=500,
                content=error_body("internal_error", "An unexpected error occurred.", request_id),
            )
        response.headers["X-Request-ID"] = request_id
        logger.info(
            "request_id=%s %s %s -> %s (%.1f ms)",
            request_id,
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - started) * 1000,
        )
        return response

    app.include_router(api_router)
    return app


_app: Optional[FastAPI] = None


def __getattr__(name: str):  # PEP 562: lazy ``app`` for ``uvicorn aiapi.main:app``
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
