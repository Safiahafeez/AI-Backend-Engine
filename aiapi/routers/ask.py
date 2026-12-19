from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from aiapi import services
from aiapi.deps import ProviderDep, SessionDep, SettingsDep
from aiapi.errors import error_responses
from aiapi.schemas import QuestionCreate
from aiapi.security import EditorUser

router = APIRouter(prefix="/ask", tags=["Questions"])


@router.post(
    "/stream",
    summary="Stream an AI answer (Server-Sent Events)",
    responses={
        200: {"content": {"text/event-stream": {}}, "description": "SSE: meta, token*, done | error"},
        **error_responses(401, 403, 404, 422, 429, 502, 503, 504),
    },
)
def ask_stream(
    request: Request,
    payload: QuestionCreate,
    session: SessionDep,
    settings: SettingsDep,
    provider: ProviderDep,
    principal: EditorUser,
) -> StreamingResponse:
    """Same as `POST /v1/questions`, but the answer arrives token by token as Server-Sent Events:
    `meta` -> `token` (many) -> `done`, or `error` if the stream breaks. The finished answer is saved."""
    chunks = services.retrieve_context(session, settings, payload.question, payload.document_id)
    if chunks:
        first, rest = services.open_stream(settings, provider, payload.question, chunks)
        provider_name = provider.name
    else:
        first, rest, provider_name = services.NO_CONTEXT_ANSWER, iter(()), "none"

    events = services.stream_events(
        engine=request.app.state.engine,
        request_id=request.state.request_id,
        payload=payload,
        principal=principal,
        chunks=chunks,
        provider_name=provider_name,
        first=first,
        rest=rest,
    )
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
