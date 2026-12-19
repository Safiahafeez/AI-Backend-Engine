"""Pydantic request / response schemas."""

from datetime import datetime
from typing import Any, Generic, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


# ---------------------------------------------------------------- errors
class ErrorBody(BaseModel):
    code: str = Field(examples=["not_found"])
    message: str = Field(examples=["Question not found."])
    request_id: str = Field(examples=["3f9c1d6a2b7e4c1f8a0d5e6b7c8d9e0f"])
    details: Optional[list[dict[str, Any]]] = None


class ErrorResponse(BaseModel):
    error: ErrorBody


# ---------------------------------------------------------------- generic
class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


# ---------------------------------------------------------------- auth
class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Lifetime in seconds")
    role: str


# ---------------------------------------------------------------- questions
class QuestionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: str = Field(min_length=3, max_length=2000, examples=["What is the refund policy?"])
    document_id: Optional[int] = Field(
        default=None, gt=0, description="Restrict the search to a single document."
    )


class SourceRef(BaseModel):
    document_id: int
    filename: str
    score: float


class QuestionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    question: str
    answer: str
    grounded: bool = Field(description="False when no relevant document text was found.")
    provider: str
    document_id: Optional[int]
    sources: list[SourceRef]
    created_by: str
    created_at: datetime


# ---------------------------------------------------------------- documents
class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    original_filename: str
    content_type: str
    size_bytes: int
    sha256: str
    uploaded_by: str
    created_at: datetime


# ---------------------------------------------------------------- jobs / reports
class ReportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(default="Activity report", min_length=1, max_length=120)
    include_answers: bool = True
    max_items: int = Field(default=20, ge=1, le=100)


class JobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    status: str = Field(description="pending | running | completed | failed")
    result: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    idempotency_key: Optional[str] = None
    created_by: str
    created_at: datetime
    updated_at: datetime
    completed_at: Optional[datetime] = None


# ---------------------------------------------------------------- admin
class CleanupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    older_than_minutes: int = Field(default=0, ge=0, le=525_600)
    include_failed: bool = False


class CleanupResult(BaseModel):
    deleted: int
