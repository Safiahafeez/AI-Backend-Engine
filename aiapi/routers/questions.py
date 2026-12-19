from typing import Annotated

from fastapi import APIRouter, Query, Response

from aiapi import repo, services
from aiapi.deps import ProviderDep, SessionDep, SettingsDep
from aiapi.errors import AppError, error_responses
from aiapi.schemas import Page, QuestionCreate, QuestionRead
from aiapi.security import EditorUser, ReaderUser

router = APIRouter(prefix="/questions", tags=["Questions"])


@router.post(
    "",
    response_model=QuestionRead,
    status_code=201,
    summary="Ask a question about the uploaded documents",
    responses=error_responses(401, 403, 404, 422, 429, 502, 503, 504),
)
def create_question(
    payload: QuestionCreate,
    session: SessionDep,
    settings: SettingsDep,
    provider: ProviderDep,
    principal: EditorUser,
) -> QuestionRead:
    """Retrieves relevant passages from the documents and asks the AI provider to answer from them.
    Requires the **editor** role. Provider calls use a timeout and automatic retries."""
    question = services.answer_question(session, settings, provider, principal, payload)
    return QuestionRead.model_validate(question)


@router.get(
    "",
    response_model=Page[QuestionRead],
    summary="Question history (newest first)",
    responses=error_responses(401, 403, 422, 429),
)
def list_questions(
    session: SessionDep,
    principal: ReaderUser,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[QuestionRead]:
    items, total = repo.list_questions(session, limit, offset)
    return Page[QuestionRead](
        items=[QuestionRead.model_validate(i) for i in items], total=total, limit=limit, offset=offset
    )


@router.get(
    "/{question_id}",
    response_model=QuestionRead,
    summary="Get one question",
    responses=error_responses(401, 403, 404, 422, 429),
)
def get_question(question_id: int, session: SessionDep, principal: ReaderUser) -> QuestionRead:
    question = repo.get_question(session, question_id)
    if question is None:
        raise AppError(404, "not_found", "Question not found.")
    return QuestionRead.model_validate(question)


@router.delete(
    "/{question_id}",
    status_code=204,
    summary="Delete a question",
    responses=error_responses(401, 403, 404, 422, 429),
)
def delete_question(question_id: int, session: SessionDep, principal: EditorUser) -> Response:
    if not repo.delete_question(session, question_id):
        raise AppError(404, "not_found", "Question not found.")
    return Response(status_code=204)
