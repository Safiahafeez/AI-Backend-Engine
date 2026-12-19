"""Shared FastAPI dependencies (easy to replace with ``app.dependency_overrides`` in tests)."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlmodel import Session

from aiapi.config import Settings
from aiapi.providers import AIProvider


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine, expire_on_commit=False) as session:
        yield session


def get_provider(request: Request) -> AIProvider:
    return request.app.state.provider


SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionDep = Annotated[Session, Depends(get_session)]
ProviderDep = Annotated[AIProvider, Depends(get_provider)]
