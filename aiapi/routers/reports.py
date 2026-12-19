from typing import Annotated, Optional

from fastapi import APIRouter, BackgroundTasks, Header, Request, Response

from aiapi import repo, services
from aiapi.deps import SessionDep
from aiapi.errors import AppError, error_responses
from aiapi.schemas import JobRead, ReportCreate
from aiapi.security import EditorUser, ReaderUser

router = APIRouter(tags=["Reports & Jobs"])


@router.post(
    "/reports",
    response_model=JobRead,
    status_code=202,
    summary="Start report generation (background job)",
    responses={
        200: {"model": JobRead, "description": "Idempotent replay: the existing job is returned"},
        **error_responses(401, 403, 409, 422, 429),
    },
)
def start_report(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    session: SessionDep,
    principal: EditorUser,
    payload: Optional[ReportCreate] = None,
    idempotency_key: Annotated[
        Optional[str],
        Header(
            alias="Idempotency-Key",
            min_length=1,
            max_length=128,
            pattern=r"^[A-Za-z0-9._:\-]+$",
            description="Repeat the same key to get the same job back instead of creating a new one.",
        ),
    ] = None,
) -> JobRead:
    """Returns `202` with a job to poll at `GET /v1/jobs/{id}`.
    If `Idempotency-Key` was already used by you with the same body, the existing job is returned
    with `200` and `Idempotency-Replayed: true`; with a different body the API answers `409`."""
    job, created = services.create_report_job(session, principal, payload or ReportCreate(), idempotency_key)
    if created:
        background_tasks.add_task(services.run_report_job, request.app.state.engine, job.id)
    else:
        response.status_code = 200
        response.headers["Idempotency-Replayed"] = "true"
    return JobRead.model_validate(job)


@router.get(
    "/jobs/{job_id}",
    response_model=JobRead,
    summary="Check background job status",
    responses=error_responses(401, 403, 404, 429),
)
def get_job(job_id: str, session: SessionDep, principal: ReaderUser) -> JobRead:
    job = repo.get_job(session, job_id)
    if job is None:
        raise AppError(404, "not_found", "Job not found.")
    return JobRead.model_validate(job)
