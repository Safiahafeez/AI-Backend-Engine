"""Persistence layer: engine creation and all database queries."""

from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import create_engine, func
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, col, select

from aiapi.models import Document, Job, Question, utcnow


# ------------------------------------------------------------------ engine
def build_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    kwargs: dict[str, Any] = {}
    if url.get_backend_name() == "sqlite":
        kwargs["connect_args"] = {"check_same_thread": False}
        if url.database in (None, "", ":memory:"):
            kwargs["poolclass"] = StaticPool
        else:
            Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    return create_engine(database_url, **kwargs)


def init_db(engine: Engine) -> None:
    SQLModel.metadata.create_all(engine)


# ------------------------------------------------------------------ questions
def create_question(session: Session, **fields: Any) -> Question:
    question = Question(**fields)
    session.add(question)
    session.commit()
    session.refresh(question)
    return question


def get_question(session: Session, question_id: int) -> Optional[Question]:
    return session.get(Question, question_id)


def list_questions(session: Session, limit: int, offset: int) -> tuple[list[Question], int]:
    total = session.exec(select(func.count()).select_from(Question)).one()
    items = session.exec(
        select(Question).order_by(col(Question.id).desc()).offset(offset).limit(limit)
    ).all()
    return list(items), total


def delete_question(session: Session, question_id: int) -> bool:
    question = session.get(Question, question_id)
    if question is None:
        return False
    session.delete(question)
    session.commit()
    return True


def recent_questions(session: Session, limit: int) -> list[Question]:
    return list(session.exec(select(Question).order_by(col(Question.id).desc()).limit(limit)).all())


# ------------------------------------------------------------------ documents
def create_document(session: Session, **fields: Any) -> Document:
    document = Document(**fields)
    session.add(document)
    session.commit()
    session.refresh(document)
    return document


def get_document(session: Session, document_id: int) -> Optional[Document]:
    return session.get(Document, document_id)


def list_documents(session: Session, limit: int, offset: int) -> tuple[list[Document], int]:
    total = session.exec(select(func.count()).select_from(Document)).one()
    items = session.exec(
        select(Document).order_by(col(Document.id).desc()).offset(offset).limit(limit)
    ).all()
    return list(items), total


# ------------------------------------------------------------------ jobs
def create_job(session: Session, **fields: Any) -> Job:
    """May raise ``IntegrityError`` if (created_by, idempotency_key) already exists."""
    job = Job(**fields)
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def get_job(session: Session, job_id: str) -> Optional[Job]:
    return session.get(Job, job_id)


def find_job_by_key(session: Session, owner: str, key: str) -> Optional[Job]:
    return session.exec(
        select(Job).where(Job.created_by == owner, Job.idempotency_key == key)
    ).first()


def update_job(session: Session, job: Job, **fields: Any) -> Job:
    for name, value in fields.items():
        setattr(job, name, value)
    job.updated_at = utcnow()
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def delete_finished_jobs(session: Session, cutoff: datetime, include_failed: bool) -> int:
    statuses = ["completed"] + (["failed"] if include_failed else [])
    jobs = session.exec(
        select(Job).where(col(Job.status).in_(statuses), col(Job.completed_at) <= cutoff)
    ).all()
    for job in jobs:
        session.delete(job)
    session.commit()
    return len(jobs)


# ------------------------------------------------------------------ reporting
def report_stats(session: Session) -> dict[str, int]:
    questions = session.exec(select(func.count()).select_from(Question)).one()
    grounded = session.exec(
        select(func.count()).select_from(Question).where(col(Question.grounded).is_(True))
    ).one()
    documents = session.exec(select(func.count()).select_from(Document)).one()
    return {"questions": questions, "grounded_questions": grounded, "documents": documents}
