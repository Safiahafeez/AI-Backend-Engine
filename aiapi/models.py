"""SQLModel tables."""

from datetime import datetime, timezone
from typing import Any, Optional
from uuid import uuid4

from pydantic import NaiveDatetime
from sqlalchemy import JSON, Column, UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    """Naive UTC timestamp (SQLite does not store timezone information)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Document(SQLModel, table=True):
    __tablename__ = "documents"

    id: Optional[int] = Field(default=None, primary_key=True)
    original_filename: str = Field(max_length=255)  # sanitized, display only
    stored_filename: str = Field(unique=True, index=True)  # server-generated, never user input
    content_type: str
    size_bytes: int
    sha256: str
    uploaded_by: str
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class Question(SQLModel, table=True):
    __tablename__ = "questions"

    id: Optional[int] = Field(default=None, primary_key=True)
    question: str
    answer: str
    grounded: bool = True
    provider: str
    document_id: Optional[int] = Field(default=None, index=True)
    sources: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    created_by: str
    created_at: NaiveDatetime = Field(default_factory=utcnow, index=True)


class Job(SQLModel, table=True):
    __tablename__ = "jobs"
    # The same user can never create two jobs with the same idempotency key.
    __table_args__ = (
        UniqueConstraint("created_by", "idempotency_key", name="uq_jobs_owner_idempotency_key"),
    )

    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    kind: str
    status: str = Field(default="pending", index=True)  # pending|running|completed|failed
    params: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    result: Optional[dict[str, Any]] = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )
    error: Optional[str] = None
    idempotency_key: Optional[str] = Field(default=None, max_length=128)
    created_by: str
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)
    completed_at: Optional[NaiveDatetime] = None
