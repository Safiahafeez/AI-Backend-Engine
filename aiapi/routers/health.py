"""Liveness and readiness probes (unauthenticated, unversioned, not rate limited)."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlmodel import Session

from aiapi import __version__, services
from aiapi.config import INSECURE_DEFAULT_SECRET

router = APIRouter(tags=["Health"])


@router.get("/health", summary="Liveness check")
def health() -> dict:
    """Returns 200 as long as the process is running."""
    return {"status": "ok", "version": __version__}


@router.get("/ready", summary="Readiness check")
def ready(request: Request) -> JSONResponse:
    """Returns 200 only if the database, upload storage and configuration are usable (else 503)."""
    settings = request.app.state.settings

    try:
        with Session(request.app.state.engine) as session:
            session.exec(text("SELECT 1"))  # type: ignore[call-overload]
        database_ok = True
    except Exception:
        database_ok = False

    storage_ok = services.check_storage(settings)

    config_ok = True
    if settings.is_production and settings.jwt_secret == INSECURE_DEFAULT_SECRET:
        config_ok = False
    if settings.ai_provider == "openai" and not settings.ai_api_key:
        config_ok = False

    checks = {
        "database": "ok" if database_ok else "fail",
        "storage": "ok" if storage_ok else "fail",
        "config": "ok" if config_ok else "fail",
    }
    is_ready = database_ok and storage_ok and config_ok
    return JSONResponse(
        status_code=200 if is_ready else 503,
        content={"status": "ready" if is_ready else "not_ready", "checks": checks},
    )
