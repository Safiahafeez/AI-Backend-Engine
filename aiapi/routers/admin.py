from typing import Optional

from fastapi import APIRouter

from aiapi import services
from aiapi.deps import SessionDep
from aiapi.errors import error_responses
from aiapi.schemas import CleanupRequest, CleanupResult
from aiapi.security import AdminUser

router = APIRouter(prefix="/admin", tags=["Admin"])


@router.post(
    "/cleanup",
    response_model=CleanupResult,
    summary="Delete finished background jobs",
    responses=error_responses(401, 403, 422, 429),
)
def cleanup(
    session: SessionDep, principal: AdminUser, payload: Optional[CleanupRequest] = None
) -> CleanupResult:
    """Deletes completed jobs (and failed ones if `include_failed`) older than `older_than_minutes`.
    Pending and running jobs are never touched. Requires the **admin** role."""
    deleted = services.cleanup_jobs(session, payload or CleanupRequest())
    return CleanupResult(deleted=deleted)
