# Orbit Docs AI API - Module 8 Assignment

**PSEB AI Engineering Bootcamp - Module 8: Production-Style AI Backend API**

| | |
|---|---|
| Student | Safia Hafeez (TRN-ID: TRN-2026-000280) |
| GitHub | https://github.com/Safiahafeez/AI-Backend-Engine |

A secure, reliable FastAPI backend where users upload documents, ask questions answered **from those documents**
by an AI provider, stream answers, manage history, and generate reports in the background.

> **Quick start**
> ```bash
> python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
> pip install -r requirements.txt
> cp .env.example .env                                    # Windows: copy .env.example .env
> uvicorn aiapi.main:app --reload
> ```
> Open **http://127.0.0.1:8000/docs** (Swagger UI). Run tests with `pytest`.

---

## 1. Features mapped to the grading rubric

| Component | Marks | Where / how it is implemented |
|---|---|---|
| FastAPI architecture | 10 | `aiapi/routers/*` (thin HTTP layer) -> `services.py` (business logic) -> `repo.py` (DB). Pydantic models in `schemas.py`. All business endpoints are versioned under `/v1`. App factory `create_app()` in `main.py`. |
| Database | 10 | SQLModel + SQLite (`models.py`, `repo.py`): `documents`, `questions`, `jobs` tables. Full CRUD for questions, persistence verified by a restart test. |
| Authentication | 10 | `X-API-Key` header **or** JWT (`Authorization: Bearer`). `POST /v1/auth/token` swaps an API key for a signed, expiring JWT (HS256, issuer + `exp` + `role` required). Keys are compared in constant time. |
| Authorization | 10 | Roles **reader < editor < admin** enforced with `require_role()` dependencies (see matrix below). 401 = not authenticated, 403 = not allowed. |
| Rate limiting | 5 | Sliding-window limiter per credential (or client IP if anonymous) on all `/v1/*` routes. Returns **HTTP 429** with `Retry-After` and `X-RateLimit-*` headers. |
| AI integration | 10 | Document-grounded answers: uploaded files are chunked, the best passages are retrieved by keyword overlap, and only those passages are sent to the provider with an "answer only from context" prompt. Sources are returned with every answer. If nothing relevant is found, the provider is **not** called and the answer says so (`grounded: false`). |
| Provider reliability | 10 | `providers.py`: request timeout, retries with exponential backoff for timeouts/429/5xx, no retry for permanent errors, and every failure is mapped to a safe API error (504 / 503 / 502). Provider crashes are logged server-side and **never leak details** to the client. |
| Document upload | 5 | Extension allow-list (`.txt .md .csv .json`), content-type check, size limit (chunked read -> 413), UTF-8 / no-binary content check, sanitised display filename, **random server-generated stored name** (`uuid4.ext`), exclusive file creation, path-traversal guard. |
| Background jobs | 10 | `POST /v1/reports` returns `202` + job id; a background task runs the report; poll `GET /v1/jobs/{id}` (`pending -> running -> completed/failed`). **Idempotency** via the `Idempotency-Key` header (see section 5). |
| Error handling | 5 | One error shape everywhere + `X-Request-ID` header; correct status codes; validation errors never echo the submitted input. |
| Automated testing | 10 | **125 pytest tests** covering every mandatory scenario; the AI provider is replaced with `app.dependency_overrides[get_provider]`. |
| Documentation | 5 | This README, Swagger UI (`/docs`), ReDoc (`/redoc`), documented error responses on every endpoint. |

---

## 2. Setup

Requirements: Python 3.10+ (tested on 3.13; Docker image uses 3.12).

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                 # then edit the secrets
uvicorn aiapi.main:app --reload --port 8000
```

* Swagger UI: http://127.0.0.1:8000/docs
* Health: `GET /health` - Readiness: `GET /ready`

### Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `JWT_SECRET` | *(insecure placeholder)* | **Set a long random value.** In `APP_ENV=production` `/ready` fails while the placeholder is used. |
| `API_KEYS` | empty | `subject:key:role,...` - roles `reader`/`editor`/`admin`, keys >= 8 chars. Nobody can log in until you define at least one. |
| `AI_PROVIDER` | `mock` | `mock` (offline) or `openai` (any OpenAI-compatible API). |
| `AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL` | - | Used when `AI_PROVIDER=openai`. |
| `PROVIDER_TIMEOUT_SECONDS` / `PROVIDER_MAX_RETRIES` / `PROVIDER_BACKOFF_SECONDS` | 15 / 2 / 0.5 | Reliability settings. |
| `RATE_LIMIT_REQUESTS` / `RATE_LIMIT_WINDOW_SECONDS` | 60 / 60 | Max requests per window per credential. |
| `MAX_UPLOAD_BYTES` | 2000000 | Upload size limit. |
| `DATABASE_URL`, `UPLOAD_DIR` | `sqlite:///./data/app.db`, `data/uploads` | Storage locations. |

### Using a real AI provider

The `openai` provider speaks the standard `/chat/completions` protocol, so one setting block covers many services:

```env
# OpenAI
AI_PROVIDER=openai
AI_API_KEY=sk-...
AI_BASE_URL=https://api.openai.com/v1
AI_MODEL=gpt-4o-mini

# Groq:        AI_BASE_URL=https://api.groq.com/openai/v1
# Gemini:      AI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
# OpenRouter:  AI_BASE_URL=https://openrouter.ai/api/v1
# Ollama:      AI_BASE_URL=http://localhost:11434/v1   (AI_API_KEY can be any text)
```

Put the key only in `.env` (git-ignored). Check the provider's documentation for current model names.

---

## 3. Authentication and roles

Send **either** header:

```
X-API-Key: <your key>
Authorization: Bearer <jwt>
```

Get a JWT:

```bash
curl -X POST http://127.0.0.1:8000/v1/auth/token -H "X-API-Key: dev-editor-key-change-me"
# {"access_token":"eyJ...","token_type":"bearer","expires_in":1800,"role":"editor"}
```

In Swagger UI click **Authorize** and paste an API key (or the JWT) once; every call then includes it.

| Endpoint | reader | editor | admin |
|---|:-:|:-:|:-:|
| `GET /v1/questions`, `GET /v1/questions/{id}`, `GET /v1/documents`, `GET /v1/jobs/{id}` | yes | yes | yes |
| `POST /v1/questions`, `POST /v1/ask/stream`, `DELETE /v1/questions/{id}` | - | yes | yes |
| `POST /v1/documents`, `POST /v1/reports` | - | yes | yes |
| `POST /v1/admin/cleanup` | - | - | yes |
| `/health`, `/ready` | public | public | public |
| `POST /v1/auth/token` | needs a valid API key | | |

---

## 4. Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | Liveness |
| GET | `/ready` | Readiness: database, upload storage, configuration (503 if any fails) |
| POST | `/v1/auth/token` | API key -> JWT |
| POST | `/v1/questions` | Ask a question (grounded in documents) |
| GET | `/v1/questions?limit=&offset=` | History, newest first, paginated |
| GET | `/v1/questions/{id}` | One question |
| DELETE | `/v1/questions/{id}` | Delete (204) |
| POST | `/v1/documents` | Upload a document (multipart) |
| GET | `/v1/documents?limit=&offset=` | List documents |
| POST | `/v1/reports` | Start report job (202) - supports `Idempotency-Key` |
| GET | `/v1/jobs/{id}` | Job status / result |
| POST | `/v1/admin/cleanup` | Delete finished jobs (admin) |
| POST | `/v1/ask/stream` | Stream the answer as Server-Sent Events |

### Example session

```bash
KEY="X-API-Key: dev-editor-key-change-me"

# 1. upload a document
curl -X POST http://127.0.0.1:8000/v1/documents -H "$KEY" -F "file=@policy.txt;type=text/plain"

# 2. ask a question
curl -X POST http://127.0.0.1:8000/v1/questions -H "$KEY" -H "Content-Type: application/json" \
     -d '{"question": "What is the refund policy?"}'

# 3. stream an answer (-N disables curl buffering)
curl -N -X POST http://127.0.0.1:8000/v1/ask/stream -H "$KEY" -H "Content-Type: application/json" \
     -d '{"question": "What is the refund policy?"}'

# 4. generate a report in the background, then poll it
curl -X POST http://127.0.0.1:8000/v1/reports -H "$KEY" -H "Idempotency-Key: report-2026-12" \
     -H "Content-Type: application/json" -d '{"title": "December report"}'
curl http://127.0.0.1:8000/v1/jobs/<job id> -H "$KEY"
```

### Streaming format (SSE)

```
event: meta   data: {"request_id": "...", "grounded": true, "sources": [...]}
event: token  data: {"text": "Refunds "}        (repeated)
event: done   data: {"question_id": 12}         (answer saved)
event: error  data: {"code": "provider_error", ...}   (only if the stream breaks midway)
```

If the provider fails **before the first token**, the client gets a normal JSON error with the right HTTP status
(after retries). Once streaming has started, HTTP 200 has already been sent, so a failure becomes an `error` event
and the partial answer is not saved.

---

## 5. Design notes

**Idempotency (report jobs).** `Idempotency-Key` is optional (1-128 chars: letters, digits, `. _ : -`).
* New key -> `202 Accepted`, job created and queued.
* Same user + same key + same body -> `200 OK`, the **existing job** is returned with `Idempotency-Replayed: true`; nothing is queued again.
* Same key + different body -> `409 idempotency_conflict`.
* Keys are scoped per user. A database `UNIQUE(created_by, idempotency_key)` constraint guarantees that even
  simultaneous duplicate requests create only one job. The runner only executes jobs in `pending` state, so a job can never run twice.

**Provider reliability.** Each attempt uses an HTTP timeout. `ProviderTimeout` / `ProviderUnavailable` (network error,
429, 5xx) are retried with exponential backoff (`0.5s, 1s, ...`, capped at 5 s); `ProviderRejected` (4xx, malformed reply) is not.
After the last retry the client sees `504 provider_timeout`, `503 provider_unavailable` or `502 provider_error`
with a generic message. Any unexpected exception from a provider is logged with its traceback on the server only.

**Rate limiting.** In-memory sliding window keyed by a hash of the API key / bearer token (or the client IP for
anonymous requests); health and readiness probes are exempt. Because the counters live in process memory, they are
per-worker. For several workers/instances, swap `RateLimiter` for a Redis-backed implementation (optional bonus).

**Retrieval.** Documents are split into ~800-character chunks and ranked by keyword overlap with the question.
This keeps the project dependency-free; replacing `retrieve_context()` with embeddings / a vector store is a drop-in change.
The retrieved text is delimited as untrusted data in the prompt to reduce prompt-injection risk.

**Error format** (all errors, including 404/405/422/429/500):

```json
{"error": {"code": "forbidden", "message": "This action requires the 'editor' role or higher.",
           "request_id": "3f9c1d6a2b7e4c1f8a0d5e6b7c8d9e0f"}}
```

The same id is returned in the `X-Request-ID` response header (a valid incoming `X-Request-ID` is reused, so
requests can be traced across systems) and appears in the server log line for that request.

**Known limitations.** Documents are text only (no PDF parsing); the in-memory rate limiter is single-process;
SQLite is used as required (switch `DATABASE_URL` for PostgreSQL if you add a driver).

---

## 6. Testing

```bash
pytest                 # 125 tests, ~6 s, no network or API key needed
pytest -v              # verbose
python smoke_test.py   # end-to-end check against a RUNNING server (see file header)
```

Tests use a temporary SQLite database and upload directory per test, a scripted `FakeProvider` injected through
`app.dependency_overrides[get_provider]`, and `httpx.MockTransport` for the real HTTP provider.

| Mandatory scenario | Test file |
|---|---|
| Successful API requests | `test_questions.py`, `test_documents.py`, `test_jobs.py` |
| Invalid and expired JWTs | `test_auth.py` (expired, garbage, wrong secret, tampered payload, `alg=none`, wrong issuer/role) |
| Unauthorized and forbidden operations | `test_auth.py` (401), `test_authorization.py` (403 matrix) |
| Request validation errors | `test_questions.py`, `test_jobs.py`, `test_documents.py` |
| Rate limit exceeded | `test_rate_limit.py` |
| Provider timeout and retry | `test_provider_reliability.py`, `test_stream.py` |
| Provider crash, no internal details | `test_provider_reliability.py`, `test_errors.py` |
| Duplicate requests with idempotency keys | `test_jobs.py` |
| Secure document uploads | `test_documents.py` |
| Background job completion | `test_jobs.py` |
| Database persistence | `test_questions.py::test_data_persists_across_application_restarts` |
| Health and readiness checks | `test_health.py` |

The captured output of a full run is in `docs/pytest_results.txt`.

---

## 7. Docker (bonus)

```bash
docker build -t orbit-docs-ai .
docker run --rm -p 8000:8000 --env-file .env -v orbit-data:/app/data orbit-docs-ai
```

The container runs as a non-root user and has a `HEALTHCHECK` on `/health`.

---

## 8. Project structure

```
module8_project/
  aiapi/
    main.py        app factory, request-id + rate-limit middleware
    config.py      settings (.env), roles, API-key parsing
    schemas.py     Pydantic request/response models
    models.py      SQLModel tables
    repo.py        database engine + queries
    services.py    business logic (uploads, retrieval, AI calls, jobs, streaming)
    providers.py   AI providers, timeouts, retries, error taxonomy
    security.py    API keys, JWT, roles, rate limiter
    errors.py      standard error format + handlers
    deps.py        shared FastAPI dependencies (override points for tests)
    routers/       health, auth, questions, ask (stream), documents, reports (+jobs), admin
  tests/           pytest suite (conftest.py, fakes.py, test_*.py)
  data/            SQLite file + uploads at runtime
  docs/            pytest_results.txt (+ put your screenshots here)
  requirements.txt  .env.example  Dockerfile  smoke_test.py  README.md
```

---

## 9. Submission checklist

- [ ] Fill in your name, TRN-ID and GitHub link at the top of this file.
- [ ] Run `pytest` and take a screenshot of the result -> `docs/pytest_screenshot.png`.
- [ ] Start the server, open `/docs`, click **Authorize**, run a few calls, and take Swagger UI screenshots -> `docs/swagger_*.png`.
- [ ] Push to GitHub (the `.gitignore` keeps `.env`, databases and uploads out).
- [ ] Zip as `FullName_TRN-ID_Module8.zip` - **without** `.venv`, `.env`, real API keys or passwords.
