"""Router assembly. Business endpoints live under the /v1 prefix (API versioning)."""

from fastapi import APIRouter

from aiapi.routers import admin, ask, auth, documents, health, questions, reports

api_router = APIRouter()
api_router.include_router(health.router)  # /health, /ready (unversioned)

v1 = APIRouter(prefix="/v1")
for module in (auth, questions, ask, documents, reports, admin):
    v1.include_router(module.router)
api_router.include_router(v1)
