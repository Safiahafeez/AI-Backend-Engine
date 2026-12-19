from typing import Annotated

from fastapi import APIRouter, File, Query, UploadFile

from aiapi import repo, services
from aiapi.deps import SessionDep, SettingsDep
from aiapi.errors import error_responses
from aiapi.schemas import DocumentRead, Page
from aiapi.security import EditorUser, ReaderUser

router = APIRouter(prefix="/documents", tags=["Documents"])


@router.post(
    "",
    response_model=DocumentRead,
    status_code=201,
    summary="Upload a text document",
    responses=error_responses(401, 403, 413, 415, 422, 429),
)
def upload_document(
    file: Annotated[UploadFile, File(description=".txt, .md, .csv or .json (UTF-8 text)")],
    session: SessionDep,
    settings: SettingsDep,
    principal: EditorUser,
) -> DocumentRead:
    """Validates extension, content type, size and content; stores the file under a random server-generated
    name (the client filename is sanitised and kept for display only). Requires the **editor** role."""
    document = services.store_upload(session, settings, file, principal)
    return DocumentRead.model_validate(document)


@router.get(
    "",
    response_model=Page[DocumentRead],
    summary="List documents (newest first)",
    responses=error_responses(401, 403, 422, 429),
)
def list_documents(
    session: SessionDep,
    principal: ReaderUser,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[DocumentRead]:
    items, total = repo.list_documents(session, limit, offset)
    return Page[DocumentRead](
        items=[DocumentRead.model_validate(i) for i in items], total=total, limit=limit, offset=offset
    )
