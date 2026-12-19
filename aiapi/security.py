"""Authentication (API keys + JWT), role-based authorization and rate limiting."""

import hashlib
import hmac
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated, Callable, Optional

import jwt
from fastapi import Depends, Security
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from aiapi.config import ROLE_RANK, ApiKeyEntry, Settings
from aiapi.deps import get_settings
from aiapi.errors import AppError

JWT_ISSUER = "orbit-docs-ai-api"

bearer_scheme = HTTPBearer(
    auto_error=False, description="JWT obtained from POST /v1/auth/token"
)
api_key_scheme = APIKeyHeader(
    name="X-API-Key", auto_error=False, description="Static API key issued by the administrator"
)


@dataclass(frozen=True)
class Principal:
    subject: str
    role: str
    auth_method: str  # "api_key" | "jwt"


# ------------------------------------------------------------------ API keys
def match_api_key(settings: Settings, presented: str) -> Optional[ApiKeyEntry]:
    """Constant-time lookup: every configured key is compared, no early exit."""
    match: Optional[ApiKeyEntry] = None
    presented_bytes = presented.encode("utf-8")
    for entry in settings.api_key_entries:
        if hmac.compare_digest(entry.key.encode("utf-8"), presented_bytes):
            match = entry
    return match


# ------------------------------------------------------------------ JWT
def create_access_token(
    settings: Settings, subject: str, role: str, expires_delta: Optional[timedelta] = None
) -> tuple[str, int]:
    """Return ``(token, expires_in_seconds)``."""
    lifetime = expires_delta if expires_delta is not None else timedelta(minutes=settings.jwt_expire_minutes)
    now = datetime.now(timezone.utc)
    claims = {
        "sub": subject,
        "role": role,
        "iss": JWT_ISSUER,
        "iat": now,
        "exp": now + lifetime,
    }
    token = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, int(lifetime.total_seconds())


def decode_access_token(settings: Settings, token: str) -> Principal:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            issuer=JWT_ISSUER,
            options={"require": ["exp", "sub", "role", "iss"]},
        )
    except jwt.ExpiredSignatureError:
        raise AppError(
            401, "token_expired", "The access token has expired.", headers={"WWW-Authenticate": "Bearer"}
        ) from None
    except jwt.InvalidTokenError:
        raise AppError(
            401, "invalid_token", "The access token is invalid.", headers={"WWW-Authenticate": "Bearer"}
        ) from None

    role = claims.get("role")
    subject = claims.get("sub")
    if role not in ROLE_RANK or not isinstance(subject, str) or not subject:
        raise AppError(
            401, "invalid_token", "The access token is invalid.", headers={"WWW-Authenticate": "Bearer"}
        )
    return Principal(subject=subject, role=role, auth_method="jwt")


# ------------------------------------------------------------------ dependencies
def get_principal(
    bearer: Annotated[Optional[HTTPAuthorizationCredentials], Security(bearer_scheme)],
    api_key: Annotated[Optional[str], Security(api_key_scheme)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Principal:
    """Authenticate with a Bearer JWT or an X-API-Key header (JWT wins if both are sent)."""
    if bearer is not None:
        return decode_access_token(settings, bearer.credentials)
    if api_key:
        entry = match_api_key(settings, api_key)
        if entry is None:
            raise AppError(
                401, "invalid_api_key", "The API key is invalid.", headers={"WWW-Authenticate": "ApiKey"}
            )
        return Principal(subject=entry.subject, role=entry.role, auth_method="api_key")
    raise AppError(
        401,
        "not_authenticated",
        "Authentication required: send 'Authorization: Bearer <jwt>' or 'X-API-Key'.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_role(minimum: str) -> Callable[..., Principal]:
    """Dependency factory: reader < editor < admin."""

    def checker(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
        if ROLE_RANK[principal.role] < ROLE_RANK[minimum]:
            raise AppError(403, "forbidden", f"This action requires the '{minimum}' role or higher.")
        return principal

    return checker


ReaderUser = Annotated[Principal, Depends(require_role("reader"))]
EditorUser = Annotated[Principal, Depends(require_role("editor"))]
AdminUser = Annotated[Principal, Depends(require_role("admin"))]


# ------------------------------------------------------------------ rate limiting
@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after: int  # seconds


class RateLimiter:
    """In-memory sliding-window limiter (single process; use Redis to share across workers)."""

    def __init__(self, limit: int, window_seconds: int, clock: Callable[[], float] = time.monotonic):
        self.limit = limit
        self.window = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._calls = 0

    def check(self, key: str) -> RateLimitResult:
        now = self._clock()
        with self._lock:
            self._calls += 1
            if self._calls % 1000 == 0:
                self._prune(now)
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                retry_after = max(1, int(hits[0] + self.window - now) + 1)
                return RateLimitResult(False, self.limit, 0, retry_after)
            hits.append(now)
            return RateLimitResult(True, self.limit, self.limit - len(hits), 0)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def _prune(self, now: float) -> None:
        stale = [k for k, h in self._hits.items() if not h or h[-1] <= now - self.window]
        for key in stale:
            del self._hits[key]


def client_identity(authorization: Optional[str], api_key: Optional[str], client_host: str) -> str:
    """Rate-limit key: hashed credential when present, otherwise the client IP."""
    for prefix, value in (("auth", authorization), ("key", api_key)):
        if value:
            return f"{prefix}:{hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]}"
    return f"ip:{client_host}"
