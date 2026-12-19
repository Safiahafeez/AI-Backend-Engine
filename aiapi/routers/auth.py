from typing import Annotated, Optional

from fastapi import APIRouter, Security

from aiapi.deps import SettingsDep
from aiapi.errors import AppError, error_responses
from aiapi.schemas import TokenResponse
from aiapi.security import api_key_scheme, create_access_token, match_api_key

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post(
    "/token",
    response_model=TokenResponse,
    summary="Exchange an API key for a JWT",
    responses=error_responses(401, 429),
)
def issue_token(
    api_key: Annotated[Optional[str], Security(api_key_scheme)],
    settings: SettingsDep,
) -> TokenResponse:
    """Send your API key in the `X-API-Key` header; receive a short-lived JWT carrying your role."""
    entry = match_api_key(settings, api_key) if api_key else None
    if entry is None:
        raise AppError(
            401, "invalid_api_key", "A valid API key is required.", headers={"WWW-Authenticate": "ApiKey"}
        )
    token, expires_in = create_access_token(settings, entry.subject, entry.role)
    return TokenResponse(access_token=token, expires_in=expires_in, role=entry.role)
