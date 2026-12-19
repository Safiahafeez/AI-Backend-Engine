"""Business logic: uploads, retrieval, AI calls, streaming, reports and cleanup."""

import hashlib
import json
import logging
import os
import re
import tempfile
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

from fastapi import UploadFile
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from aiapi import repo
from aiapi.config import Settings
from aiapi.errors import AppError
from aiapi.models import Document, Job, Question, utcnow
from aiapi.providers import (
    AIProvider,
    ContextChunk,
    ProviderError,
    ProviderTimeout,
    ProviderUnavailable,
    call_with_retries,
)
from aiapi.schemas import CleanupRequest, QuestionCreate, ReportCreate
from aiapi.security import Principal

logger = logging.getLogger("aiapi.services")

T = TypeVar("T")

NO_CONTEXT_ANSWER = (
    "I could not find relevant information in the uploaded documents to answer this question."
)

ALLOWED_EXTENSIONS = {".txt", ".md", ".csv", ".json"}
ALLOWED_CONTENT_TYPES = {
    "text/plain",
    "text/markdown",
    "text/x-markdown",
    "text/csv",
    "application/json",
    "application/octet-stream",  # some clients send this for .md; the extension + content checks still apply
    "",
}


# =================================================================== uploads
def sanitize_filename(raw: str) -> str:
    """Return a safe display name: no directories, no control chars, bounded length."""
    name = raw.replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^\w.\- ]", "_", name)  # also removes NUL and control characters
    name = re.sub(r"\.{2,}", ".", name).strip(" .")
    if not name:
        return "upload"
    stem, ext = os.path.splitext(name)
    return f"{stem[: 100 - len(ext)]}{ext}"


def store_upload(
    session: Session, settings: Settings, upload: UploadFile, principal: Principal
) -> Document:
    if not upload.filename:
        raise AppError(422, "missing_filename", "The uploaded file has no filename.")

    display_name = sanitize_filename(upload.filename)
    extension = os.path.splitext(display_name)[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise AppError(
            415,
            "unsupported_file_type",
            f"Only these file types are allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}.",
        )

    content_type = (upload.content_type or "").split(";")[0].strip().lower()
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise AppError(415, "unsupported_content_type", f"Content type '{content_type}' is not allowed.")

    # Read in chunks so an oversized upload is rejected without loading it all in memory.
    max_bytes = settings.max_upload_bytes
    chunks: list[bytes] = []
    total = 0
    while True:
        piece = upload.file.read(64 * 1024)
        if not piece:
            break
        total += len(piece)
        if total > max_bytes:
            raise AppError(413, "file_too_large", f"The file exceeds the {max_bytes} byte limit.")
        chunks.append(piece)
    data = b"".join(chunks)

    if not data:
        raise AppError(422, "empty_file", "The uploaded file is empty.")
    if b"\x00" in data:
        raise AppError(415, "unsupported_file_content", "Binary files are not allowed.")
    try:
        data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise AppError(415, "unsupported_file_content", "Files must be UTF-8 encoded text.") from None

    upload_dir = Path(settings.upload_dir).resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}{extension}"  # never derived from user input
    target = upload_dir / stored_name
    if target.resolve().parent != upload_dir:  # defence in depth
        raise AppError(400, "bad_request", "Invalid file location.")

    with open(target, "xb") as handle:  # "x": never overwrite an existing file
        handle.write(data)
    try:
        os.chmod(target, 0o600)
    except OSError:  # e.g. Windows
        pass

    try:
        return repo.create_document(
            session,
            original_filename=display_name,
            stored_filename=stored_name,
            content_type=content_type or "application/octet-stream",
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            uploaded_by=principal.subject,
        )
    except Exception:
        target.unlink(missing_ok=True)
        raise


def _read_document_text(settings: Settings, document: Document) -> str:
    upload_dir = Path(settings.upload_dir).resolve()
    path = (upload_dir / document.stored_filename).resolve()
    if path.parent != upload_dir:
        return ""
    return path.read_text(encoding="utf-8-sig", errors="replace")


# =================================================================== retrieval
_WORD = re.compile(r"\w+", re.UNICODE)
_STOPWORDS = {
    "the", "and", "for", "are", "was", "were", "what", "when", "where", "which", "who", "whom",
    "how", "does", "did", "with", "this", "that", "these", "those", "from", "have", "has", "had",
    "into", "about", "your", "you", "can", "will", "not", "but", "any", "all", "its", "our",
}


def tokenize(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if len(w) > 2 and w not in _STOPWORDS]


def chunk_text(text: str, max_chars: int = 800) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: list[str] = []
    buffer = ""
    for paragraph in paragraphs:
        while len(paragraph) > max_chars:
            cut = paragraph.rfind(" ", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            piece, paragraph = paragraph[:cut], paragraph[cut:].lstrip()
            if buffer:
                chunks.append(buffer)
                buffer = ""
            chunks.append(piece)
        if not paragraph:
            continue
        if buffer and len(buffer) + len(paragraph) + 2 > max_chars:
            chunks.append(buffer)
            buffer = paragraph
        else:
            buffer = f"{buffer}\n\n{paragraph}" if buffer else paragraph
    if buffer:
        chunks.append(buffer)
    return chunks


def retrieve_context(
    session: Session,
    settings: Settings,
    question: str,
    document_id: Optional[int] = None,
    top_k: int = 3,
) -> list[ContextChunk]:
    """Keyword-overlap retrieval over uploaded documents (simple, dependency-free RAG)."""
    if document_id is not None:
        document = repo.get_document(session, document_id)
        if document is None:
            raise AppError(404, "document_not_found", "Document not found.")
        documents = [document]
    else:
        documents, _ = repo.list_documents(session, limit=200, offset=0)

    query = set(tokenize(question))
    if not query:
        return []

    scored: list[ContextChunk] = []
    for document in documents:
        try:
            text = _read_document_text(settings, document)
        except OSError:
            logger.warning("Document file missing for document id=%s", document.id)
            continue
        for chunk in chunk_text(text):
            overlap = len(query & set(tokenize(chunk)))
            if overlap:
                scored.append(
                    ContextChunk(
                        document_id=document.id or 0,
                        filename=document.original_filename,
                        text=chunk,
                        score=float(overlap),
                    )
                )
    scored.sort(key=lambda c: c.score, reverse=True)
    return scored[:top_k]


def build_sources(chunks: list[ContextChunk]) -> list[dict[str, Any]]:
    seen: dict[int, dict[str, Any]] = {}
    for chunk in chunks:
        if chunk.document_id not in seen:
            seen[chunk.document_id] = {
                "document_id": chunk.document_id,
                "filename": chunk.filename,
                "score": chunk.score,
            }
    return list(seen.values())


# =================================================================== provider calls
def run_provider(settings: Settings, fn: Callable[[], T]) -> T:
    """Run a provider call with retries and translate failures into safe API errors."""
    try:
        return call_with_retries(
            fn, max_retries=settings.provider_max_retries, backoff=settings.provider_backoff_seconds
        )
    except ProviderTimeout:
        logger.warning("AI provider timed out after retries")
        raise AppError(
            504, "provider_timeout", "The AI provider took too long to respond. Please try again."
        ) from None
    except ProviderUnavailable:
        logger.warning("AI provider unavailable after retries")
        raise AppError(
            503, "provider_unavailable", "The AI provider is temporarily unavailable. Please try again."
        ) from None
    except ProviderError as exc:
        logger.error("AI provider rejected the request: %s", type(exc).__name__)
        raise AppError(502, "provider_error", "The AI provider could not process the request.") from None
    except AppError:
        raise
    except Exception:  # provider crash: log everything, expose nothing
        logger.exception("AI provider crashed")
        raise AppError(502, "provider_error", "The AI provider could not process the request.") from None


def answer_question(
    session: Session,
    settings: Settings,
    provider: AIProvider,
    principal: Principal,
    payload: QuestionCreate,
) -> Question:
    chunks = retrieve_context(session, settings, payload.question, payload.document_id)

    if chunks:
        answer = run_provider(settings, lambda: provider.generate(payload.question, chunks))
        if not isinstance(answer, str) or not answer.strip():
            raise AppError(502, "provider_error", "The AI provider could not process the request.")
        answer, grounded, provider_name = answer.strip(), True, provider.name
    else:
        answer, grounded, provider_name = NO_CONTEXT_ANSWER, False, "none"

    return repo.create_question(
        session,
        question=payload.question,
        answer=answer,
        grounded=grounded,
        provider=provider_name,
        document_id=payload.document_id,
        sources=build_sources(chunks),
        created_by=principal.subject,
    )


# =================================================================== streaming (SSE)
def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def open_stream(
    settings: Settings, provider: AIProvider, question: str, chunks: list[ContextChunk]
) -> tuple[str, Iterator[str]]:
    """Open the provider stream and fetch the first token *with retries*.

    Failures before the first token become proper HTTP errors; after that the stream has
    started, so later failures are reported as an SSE ``error`` event.
    """

    def start() -> tuple[Optional[str], Iterator[str]]:
        iterator = iter(provider.stream(question, chunks))
        return next(iterator, None), iterator

    first, rest = run_provider(settings, start)
    if first is None:
        raise AppError(502, "provider_error", "The AI provider could not process the request.")
    return first, rest


def stream_events(
    *,
    engine: Engine,
    request_id: str,
    payload: QuestionCreate,
    principal: Principal,
    chunks: list[ContextChunk],
    provider_name: str,
    first: str,
    rest: Iterator[str],
) -> Iterator[str]:
    grounded = bool(chunks)
    sources = build_sources(chunks)
    yield sse("meta", {"request_id": request_id, "grounded": grounded, "sources": sources})
    pieces = [first]
    yield sse("token", {"text": first})
    try:
        for piece in rest:
            pieces.append(piece)
            yield sse("token", {"text": piece})
    except Exception:
        logger.exception("Stream failed mid-way (request_id=%s)", request_id)
        yield sse(
            "error",
            {
                "code": "provider_error",
                "message": "The AI provider stream was interrupted.",
                "request_id": request_id,
            },
        )
        return

    try:
        with Session(engine, expire_on_commit=False) as session:
            question = repo.create_question(
                session,
                question=payload.question,
                answer="".join(pieces).strip(),
                grounded=grounded,
                provider=provider_name,
                document_id=payload.document_id,
                sources=sources,
                created_by=principal.subject,
            )
            question_id = question.id
    except Exception:
        logger.exception("Could not save streamed answer (request_id=%s)", request_id)
        yield sse(
            "error",
            {"code": "internal_error", "message": "The answer could not be saved.", "request_id": request_id},
        )
        return
    yield sse("done", {"question_id": question_id})


# =================================================================== reports / jobs
def create_report_job(
    session: Session,
    principal: Principal,
    payload: ReportCreate,
    idempotency_key: Optional[str],
) -> tuple[Job, bool]:
    """Create a report job. Returns ``(job, created)``; ``created`` is False on an idempotent replay."""
    params = payload.model_dump()

    def replay(existing: Job) -> tuple[Job, bool]:
        if existing.params != params:
            raise AppError(
                409,
                "idempotency_conflict",
                "This Idempotency-Key was already used with a different request body.",
            )
        return existing, False

    if idempotency_key:
        existing = repo.find_job_by_key(session, principal.subject, idempotency_key)
        if existing:
            return replay(existing)

    try:
        job = repo.create_job(
            session,
            kind="report",
            params=params,
            idempotency_key=idempotency_key,
            created_by=principal.subject,
        )
    except IntegrityError:
        # Two identical requests raced; the unique constraint let only one through.
        session.rollback()
        existing = repo.find_job_by_key(session, principal.subject, idempotency_key or "")
        if existing is None:
            raise
        return replay(existing)
    return job, True


def build_report(session: Session, params: dict[str, Any]) -> dict[str, Any]:
    items = []
    for question in repo.recent_questions(session, params["max_items"]):
        item: dict[str, Any] = {
            "id": question.id,
            "question": question.question,
            "grounded": question.grounded,
            "created_at": question.created_at.isoformat(),
        }
        if params["include_answers"]:
            item["answer"] = question.answer
        items.append(item)
    documents, _ = repo.list_documents(session, limit=100, offset=0)
    return {
        "title": params["title"],
        "generated_at": utcnow().isoformat(),
        "totals": repo.report_stats(session),
        "recent_questions": items,
        "documents": [
            {"id": d.id, "filename": d.original_filename, "size_bytes": d.size_bytes} for d in documents
        ],
    }


def run_report_job(engine: Engine, job_id: str) -> None:
    """Background task. Safe to call twice: only a 'pending' job is ever executed."""
    with Session(engine, expire_on_commit=False) as session:
        job = repo.get_job(session, job_id)
        if job is None or job.status != "pending":
            return
        repo.update_job(session, job, status="running")
        try:
            result = build_report(session, job.params)
            repo.update_job(session, job, status="completed", result=result, completed_at=utcnow())
        except Exception:
            logger.exception("Report job %s failed", job_id)
            session.rollback()
            repo.update_job(
                session, job, status="failed", error="Report generation failed.", completed_at=utcnow()
            )


def cleanup_jobs(session: Session, request: CleanupRequest) -> int:
    cutoff = utcnow() - timedelta(minutes=request.older_than_minutes)
    return repo.delete_finished_jobs(session, cutoff, request.include_failed)


# =================================================================== readiness
def check_storage(settings: Settings) -> bool:
    try:
        directory = Path(settings.upload_dir)
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".ready-"):
            pass
        return True
    except OSError:
        return False
