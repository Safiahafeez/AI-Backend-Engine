"""Module 8 automated tests (pytest + FastAPI dependency overrides).

Covers: success paths, invalid/expired JWTs, 401/403, validation errors, rate limit (429),
provider timeout + retry, provider crash (no leaks), idempotency, secure uploads,
background jobs, DB persistence, health/readiness, request IDs, SSE streaming.
"""
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import jwt
from sqlalchemy import create_engine

from aiapi.providers import ProviderTimeout
from aiapi.security import RateLimiter
from aiapi.services import sanitize_filename
from tests.conftest import (ADMIN, DOC_TEXT, EDITOR, EDITOR2, QUESTION, READER, make_client, override_provider)


def make_token(settings, delta=timedelta(minutes=5), secret=None, role="editor", sub="bob"):
    now = datetime.now(timezone.utc)
    payload = {"sub": sub, "role": role, "iat": now, "exp": now + delta}
    return jwt.encode(payload, secret or settings.jwt_secret, algorithm="HS256")


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------- health / readiness
def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200 and resp.json() == {"status": "ok"}


def test_ready_ok(client):
    resp = client.get("/ready")
    assert resp.status_code == 200
    assert resp.json()["checks"] == {"database": "ok", "storage": "ok", "ai_provider": "ok"}


def test_ready_returns_503_when_database_is_down(client):
    client.app.state.engine = create_engine("sqlite:////definitely/not/a/real/dir/x.db")
    resp = client.get("/ready")
    assert resp.status_code == 503
    assert resp.json()["checks"]["database"] == "unavailable"


def test_ready_returns_503_when_provider_not_configured(settings):
    c = make_client(replace(settings, ai_provider="openai", openai_api_key=""))
    resp = c.get("/ready")
    assert resp.status_code == 503 and resp.json()["checks"]["ai_provider"] == "not_configured"


# ---------------------------------------------------------------- authentication
def test_token_issue_and_use(client, settings):
    resp = client.post("/v1/auth/token", headers=EDITOR)
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer" and body["role"] == "editor" and body["expires_in"] > 0
    assert client.get("/v1/questions", headers=bearer(body["access_token"])).status_code == 200


def test_token_rejects_bad_or_missing_api_key(client):
    assert client.post("/v1/auth/token", headers={"X-API-Key": "nope"}).status_code == 401
    assert client.post("/v1/auth/token").status_code == 401


def test_expired_jwt_is_rejected(client, settings):
    resp = client.get("/v1/questions", headers=bearer(make_token(settings, delta=timedelta(seconds=-10))))
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "token_expired"


def test_invalid_jwts_are_rejected(client, settings):
    garbage = client.get("/v1/questions", headers=bearer("not-a-jwt"))
    forged = client.get("/v1/questions", headers=bearer(make_token(settings, secret="x" * 40)))
    assert garbage.status_code == forged.status_code == 401
    assert garbage.json()["error"]["code"] == forged.json()["error"]["code"] == "invalid_token"


def test_jwt_with_unknown_role_is_rejected(client, settings):
    assert client.get("/v1/questions", headers=bearer(make_token(settings, role="superuser"))).status_code == 401


def test_missing_and_wrong_api_key(client):
    assert client.get("/v1/questions").json()["error"]["code"] == "not_authenticated"
    wrong = client.get("/v1/questions", headers={"X-API-Key": "wrong"})
    assert wrong.status_code == 401 and wrong.json()["error"]["code"] == "invalid_api_key"


# ---------------------------------------------------------------- authorization
def test_reader_cannot_write(client, uploaded):
    assert client.post("/v1/questions", headers=READER, json=QUESTION).status_code == 403
    assert client.post("/v1/reports", headers=READER, json={}).status_code == 403
    files = {"file": ("a.txt", b"hello", "text/plain")}
    assert client.post("/v1/documents", headers=READER, files=files).status_code == 403
    assert client.get("/v1/documents", headers=READER).status_code == 200  # but may read


def test_only_admin_can_cleanup(client):
    assert client.post("/v1/admin/cleanup", headers=EDITOR).status_code == 403
    assert client.post("/v1/admin/cleanup", headers=READER).status_code == 403
    assert client.post("/v1/admin/cleanup", headers=ADMIN).status_code == 200


def test_users_cannot_see_each_others_records_but_admin_can(client, uploaded):
    qid = client.post("/v1/questions", headers=EDITOR, json=QUESTION).json()["id"]
    assert client.get(f"/v1/questions/{qid}", headers=EDITOR2).status_code == 404
    assert client.delete(f"/v1/questions/{qid}", headers=EDITOR2).status_code == 404
    assert client.get("/v1/questions", headers=EDITOR2).json() == []
    assert client.get(f"/v1/questions/{qid}", headers=ADMIN).status_code == 200


# ---------------------------------------------------------------- questions: success + CRUD + persistence
def test_ask_get_list_delete(client, uploaded):
    resp = client.post("/v1/questions", headers=EDITOR, json=QUESTION)
    assert resp.status_code == 201
    q = resp.json()
    assert "API keys and JWT" in q["answer"] and q["sources"] == ["orbit.txt"]

    assert client.get(f"/v1/questions/{q['id']}", headers=READER).status_code == 404  # reader has no records
    assert client.get(f"/v1/questions/{q['id']}", headers=EDITOR).json()["id"] == q["id"]
    assert [x["id"] for x in client.get("/v1/questions", headers=EDITOR).json()] == [q["id"]]

    assert client.delete(f"/v1/questions/{q['id']}", headers=EDITOR).status_code == 204
    assert client.get(f"/v1/questions/{q['id']}", headers=EDITOR).status_code == 404


def test_question_without_relevant_documents_does_not_call_provider(client):
    class Boom:
        def generate(self, q, c):
            raise AssertionError("provider must not be called without context")

    override_provider(client, Boom())
    resp = client.post("/v1/questions", headers=EDITOR, json={"question": "What is the weather on Mars?"})
    assert resp.status_code == 201 and "could not find" in resp.json()["answer"] and resp.json()["sources"] == []


def test_data_persists_across_app_restarts(settings, client, uploaded):
    qid = client.post("/v1/questions", headers=EDITOR, json=QUESTION).json()["id"]
    restarted = make_client(settings)  # brand-new app + engine on the same SQLite file
    assert restarted.get(f"/v1/questions/{qid}", headers=EDITOR).status_code == 200
    assert len(restarted.get("/v1/documents", headers=EDITOR).json()) == 1


# ---------------------------------------------------------------- validation
def test_validation_errors_are_standardised(client):
    for bad in ({"question": "hi"}, {}, {"question": "x" * 2001}, {"question": "ok question", "document_ids": "abc"}):
        resp = client.post("/v1/questions", headers=EDITOR, json=bad)
        assert resp.status_code == 422
        err = resp.json()["error"]
        assert err["code"] == "validation_error" and err["request_id"] and err["details"]
    assert client.get("/v1/questions?limit=0", headers=READER).status_code == 422
    assert client.get("/v1/questions/not-a-number", headers=READER).status_code == 422


def test_unknown_route_uses_standard_error_shape(client):
    resp = client.get("/v1/nope")
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"


def test_request_id_is_generated_and_echoed(client):
    assert len(client.get("/health").headers["X-Request-ID"]) >= 8
    resp = client.get("/v1/questions", headers={"X-Request-ID": "trace-123"})  # 401 -> error body carries it too
    assert resp.headers["X-Request-ID"] == "trace-123" and resp.json()["error"]["request_id"] == "trace-123"
    unsafe = client.get("/health", headers={"X-Request-ID": "bad id\twith spaces"})
    assert unsafe.headers["X-Request-ID"] != "bad id\twith spaces"


# ---------------------------------------------------------------- rate limiting
def test_rate_limit_returns_429(settings):
    c = make_client(replace(settings, rate_limit_requests=3, rate_limit_window_seconds=60))
    for _ in range(3):
        assert c.get("/v1/questions", headers=READER).status_code == 200
    resp = c.get("/v1/questions", headers=READER)
    assert resp.status_code == 429
    assert resp.json()["error"]["code"] == "rate_limit_exceeded" and int(resp.headers["Retry-After"]) >= 1
    assert c.get("/v1/questions", headers=EDITOR).status_code == 200  # other clients are unaffected
    assert c.get("/health").status_code == 200  # health is never limited


def test_rate_limiter_window_resets():
    now = [0.0]
    limiter = RateLimiter(2, 10, clock=lambda: now[0])
    assert limiter.hit("k")[0] and limiter.hit("k")[0]
    assert limiter.hit("k")[0] is False
    now[0] = 11
    assert limiter.hit("k")[0] is True


# ---------------------------------------------------------------- AI provider reliability
class Flaky:
    def __init__(self, failures, exc):
        self.calls, self.failures, self.exc = 0, failures, exc

    def generate(self, question, context):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.exc
        return "recovered answer"


def test_provider_timeout_is_retried_then_succeeds(client, uploaded):
    flaky = Flaky(2, ProviderTimeout("slow"))
    override_provider(client, flaky, attempts=3)
    resp = client.post("/v1/questions", headers=EDITOR, json=QUESTION)
    assert resp.status_code == 201 and resp.json()["answer"] == "recovered answer"
    assert flaky.calls == 3


def test_provider_timeout_exhausts_retries_and_returns_504(client, uploaded):
    flaky = Flaky(99, ProviderTimeout("slow"))
    override_provider(client, flaky, attempts=3)
    resp = client.post("/v1/questions", headers=EDITOR, json=QUESTION)
    assert resp.status_code == 504 and resp.json()["error"]["code"] == "provider_timeout"
    assert flaky.calls == 3


def test_hung_provider_hits_hard_timeout(client, uploaded):
    class Hung:
        def generate(self, q, c):
            time.sleep(0.4)
            return "too late"

    override_provider(client, Hung(), timeout=0.05, attempts=2)
    resp = client.post("/v1/questions", headers=EDITOR, json=QUESTION)
    assert resp.status_code == 504 and resp.json()["error"]["code"] == "provider_timeout"


def test_provider_crash_does_not_leak_internals(client, uploaded):
    flaky = Flaky(99, RuntimeError("db password=hunter2 at /srv/secret/path.py"))
    override_provider(client, flaky)
    resp = client.post("/v1/questions", headers=EDITOR, json=QUESTION)
    assert resp.status_code == 502 and resp.json()["error"]["code"] == "provider_unavailable"
    for leaked in ("hunter2", "secret", "Traceback", "RuntimeError", ".py"):
        assert leaked not in resp.text


def test_non_retryable_provider_error_is_not_retried(client, uploaded):
    from aiapi.providers import ProviderError

    flaky = Flaky(99, ProviderError("bad credentials", retryable=False))
    override_provider(client, flaky, attempts=3)
    assert client.post("/v1/questions", headers=EDITOR, json=QUESTION).status_code == 502
    assert flaky.calls == 1


def test_unhandled_exception_returns_generic_500(client):
    @client.app.get("/boom")
    def boom():
        raise RuntimeError("super secret internals")

    resp = client.get("/boom")
    assert resp.status_code == 500 and resp.json()["error"]["code"] == "internal_error"
    assert "secret" not in resp.text and resp.json()["error"]["request_id"]


# ---------------------------------------------------------------- streaming
def test_stream_endpoint_sends_sse_events(client, uploaded):
    resp = client.post("/v1/ask/stream", headers=EDITOR, json=QUESTION)
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
    assert resp.text.count("data: ") > 2 and "event: done" in resp.text
    assert client.post("/v1/ask/stream", headers=READER, json=QUESTION).status_code == 403


def test_stream_provider_failure_is_a_clean_http_error(client, uploaded):
    override_provider(client, Flaky(99, ProviderTimeout("slow")), attempts=2)
    resp = client.post("/v1/ask/stream", headers=EDITOR, json=QUESTION)
    assert resp.status_code == 504 and resp.json()["error"]["code"] == "provider_timeout"


# ---------------------------------------------------------------- secure uploads
def upload(client, name, data, ctype="text/plain", headers=EDITOR):
    return client.post("/v1/documents", headers=headers, files={"file": (name, data, ctype)})


def test_upload_success_and_listing(client, settings):
    resp = upload(client, "notes.md", b"# Notes\nhello", "text/markdown")
    assert resp.status_code == 201
    assert resp.json()["filename"] == "notes.md" and resp.json()["size_bytes"] == 13
    assert [d["filename"] for d in client.get("/v1/documents", headers=EDITOR).json()] == ["notes.md"]
    assert client.get("/v1/documents", headers=EDITOR2).json() == []


def test_upload_path_traversal_is_neutralised(client, settings):
    resp = upload(client, "../../etc/passwd.txt", b"hello")
    assert resp.status_code == 201
    assert resp.json()["filename"] == "passwd.txt"
    stored = list(settings.upload_dir.iterdir())
    assert len(stored) == 1 and stored[0].parent == settings.upload_dir
    assert "passwd" not in stored[0].name and stored[0].suffix == ".txt"  # random uuid name on disk


def test_upload_rejects_bad_extension_content_type_binary_empty_and_oversize(client, settings):
    assert upload(client, "malware.exe", b"hello").status_code == 415
    assert upload(client, "noextension", b"hello").status_code == 415
    assert upload(client, "a.txt", b"hello", "application/x-msdownload").status_code == 415
    assert upload(client, "a.txt", b"abc\x00def").status_code == 415
    assert upload(client, "a.txt", b"\xff\xfe\xfa").status_code == 415
    assert upload(client, "a.txt", b"").status_code == 400
    small = make_client(replace(settings, max_upload_bytes=10))
    resp = upload(small, "big.txt", b"x" * 11)
    assert resp.status_code == 413 and resp.json()["error"]["code"] == "file_too_large"
    assert not settings.upload_dir.exists() or list(settings.upload_dir.iterdir()) == []  # nothing stored


def test_sanitize_filename():
    assert sanitize_filename("../../a b.txt") == "a_b.txt"
    assert sanitize_filename("C:\\Users\\x\\report.csv") == "report.csv"
    assert sanitize_filename("evil\x00.txt") == "evil.txt"


# ---------------------------------------------------------------- background jobs + idempotency
def test_report_job_completes_in_background(client, settings, uploaded):
    client.post("/v1/questions", headers=EDITOR, json=QUESTION)
    resp = client.post("/v1/reports", headers=EDITOR, json={"title": "Weekly"})
    assert resp.status_code == 202 and resp.json()["status"] == "pending"
    job = client.get(f"/v1/jobs/{resp.json()['id']}", headers=EDITOR).json()
    assert job["status"] == "completed"
    assert job["result"]["question_count"] == 1 and job["result"]["document_count"] == 1
    assert (settings.reports_dir / job["result"]["report_file"]).read_text().startswith("Weekly")


def test_idempotency_key_prevents_duplicate_jobs(client):
    h = {**EDITOR, "Idempotency-Key": "abc-123"}
    first = client.post("/v1/reports", headers=h, json={"title": "T"})
    second = client.post("/v1/reports", headers=h, json={"title": "T"})
    assert first.status_code == 202 and second.status_code == 200
    assert second.headers["Idempotent-Replay"] == "true" and first.json()["id"] == second.json()["id"]
    other = client.post("/v1/reports", headers={**EDITOR, "Idempotency-Key": "different"}, json={"title": "T"})
    assert other.json()["id"] != first.json()["id"]
    nokey1, nokey2 = (client.post("/v1/reports", headers=EDITOR, json={}).json()["id"] for _ in range(2))
    assert nokey1 != nokey2


def test_idempotency_key_reuse_with_different_payload_is_conflict(client):
    h = {**EDITOR, "Idempotency-Key": "k1"}
    assert client.post("/v1/reports", headers=h, json={"title": "A"}).status_code == 202
    resp = client.post("/v1/reports", headers=h, json={"title": "B"})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "idempotency_key_reused"


def test_idempotency_keys_are_scoped_per_user(client):
    a = client.post("/v1/reports", headers={**EDITOR, "Idempotency-Key": "same"}, json={}).json()["id"]
    b = client.post("/v1/reports", headers={**EDITOR2, "Idempotency-Key": "same"}, json={}).json()["id"]
    assert a != b


def test_job_visibility_and_not_found(client):
    job_id = client.post("/v1/reports", headers=EDITOR, json={}).json()["id"]
    assert client.get(f"/v1/jobs/{job_id}", headers=EDITOR2).status_code == 404
    assert client.get(f"/v1/jobs/{job_id}", headers=ADMIN).status_code == 200
    assert client.get("/v1/jobs/unknown", headers=EDITOR).status_code == 404


def test_cleanup_removes_completed_jobs_and_files(client, settings):
    job_id = client.post("/v1/reports", headers=EDITOR, json={}).json()["id"]
    assert list(settings.reports_dir.iterdir())
    assert client.post("/v1/admin/cleanup?older_than_minutes=60", headers=ADMIN).json() == {"deleted_jobs": 0}
    assert client.post("/v1/admin/cleanup", headers=ADMIN).json() == {"deleted_jobs": 1}
    assert client.get(f"/v1/jobs/{job_id}", headers=EDITOR).status_code == 404
    assert list(settings.reports_dir.iterdir()) == []
