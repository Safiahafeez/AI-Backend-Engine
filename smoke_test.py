"""End-to-end smoke test against a RUNNING server.

    1. cp .env.example .env
    2. uvicorn aiapi.main:app --port 8000
    3. python smoke_test.py            (in another terminal)

Environment overrides: BASE_URL, SMOKE_ADMIN_KEY, SMOKE_EDITOR_KEY, SMOKE_READER_KEY.
Exit code is 0 when every check passes, 1 otherwise.
"""

import os
import sys
import time
import uuid

import httpx

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
ADMIN_KEY = os.getenv("SMOKE_ADMIN_KEY", "dev-admin-key-change-me")
EDITOR_KEY = os.getenv("SMOKE_EDITOR_KEY", "dev-editor-key-change-me")
READER_KEY = os.getenv("SMOKE_READER_KEY", "dev-reader-key-change-me")

DOCUMENT = (
    b"Orbit Docs smoke-test document.\n\n"
    b"The warranty period is 24 months from the date of delivery.\n"
)

failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not condition else ""))
    if not condition:
        failures.append(name)


def main() -> int:
    client = httpx.Client(base_url=BASE_URL, timeout=20)
    admin, editor, reader = ({"X-API-Key": k} for k in (ADMIN_KEY, EDITOR_KEY, READER_KEY))

    try:
        r = client.get("/health")
    except httpx.HTTPError as exc:
        print(f"Cannot reach {BASE_URL}: {exc}\nStart the server first (see README).")
        return 1
    check("GET /health", r.status_code == 200 and r.json()["status"] == "ok", r.text)
    check("health has X-Request-ID", bool(r.headers.get("x-request-id")))

    r = client.get("/ready")
    check("GET /ready", r.status_code == 200, r.text)

    r = client.get("/v1/questions")
    check("unauthenticated request -> 401", r.status_code == 401, r.text)

    r = client.post("/v1/auth/token", headers=editor)
    check("POST /v1/auth/token", r.status_code == 200 and r.json()["role"] == "editor", r.text)
    bearer = {"Authorization": f"Bearer {r.json().get('access_token', '')}"}

    r = client.post("/v1/questions", headers=reader, json={"question": "What is the warranty?"})
    check("reader cannot ask (403)", r.status_code == 403, r.text)

    r = client.post(
        "/v1/documents", headers=bearer, files={"file": ("warranty.txt", DOCUMENT, "text/plain")}
    )
    check("POST /v1/documents (JWT)", r.status_code == 201, r.text)

    r = client.post(
        "/v1/documents", headers=editor, files={"file": ("evil.exe", b"MZ", "application/octet-stream")}
    )
    check("bad upload rejected (415)", r.status_code == 415, r.text)

    r = client.get("/v1/documents", headers=reader)
    check("GET /v1/documents", r.status_code == 200 and r.json()["total"] >= 1, r.text)

    r = client.post("/v1/questions", headers=bearer, json={"question": "How long is the warranty period?"})
    check("POST /v1/questions", r.status_code == 201 and r.json()["grounded"], r.text)
    question_id = r.json().get("id")

    r = client.get(f"/v1/questions/{question_id}", headers=reader)
    check("GET /v1/questions/{id}", r.status_code == 200, r.text)

    r = client.get("/v1/questions", headers=reader)
    check("GET /v1/questions", r.status_code == 200 and r.json()["total"] >= 1, r.text)

    with client.stream(
        "POST", "/v1/ask/stream", headers=editor, json={"question": "warranty period length"}
    ) as stream:
        body = "".join(stream.iter_text())
    check("POST /v1/ask/stream", stream.status_code == 200 and "event: done" in body, body[:200])

    key = f"smoke-{uuid.uuid4().hex[:8]}"
    first = client.post("/v1/reports", headers={**editor, "Idempotency-Key": key}, json={"title": "Smoke"})
    again = client.post("/v1/reports", headers={**editor, "Idempotency-Key": key}, json={"title": "Smoke"})
    check("POST /v1/reports -> 202", first.status_code == 202, first.text)
    check(
        "idempotent replay -> same job",
        again.status_code == 200 and again.json()["id"] == first.json()["id"],
        again.text,
    )

    job_id = first.json()["id"]
    status = "pending"
    for _ in range(50):
        status = client.get(f"/v1/jobs/{job_id}", headers=reader).json()["status"]
        if status in ("completed", "failed"):
            break
        time.sleep(0.2)
    check("GET /v1/jobs/{id} completes", status == "completed", status)

    r = client.post("/v1/admin/cleanup", headers=editor)
    check("editor cannot cleanup (403)", r.status_code == 403, r.text)
    r = client.post("/v1/admin/cleanup", headers=admin)
    check("POST /v1/admin/cleanup (admin)", r.status_code == 200 and "deleted" in r.json(), r.text)

    r = client.delete(f"/v1/questions/{question_id}", headers=editor)
    check("DELETE /v1/questions/{id}", r.status_code == 204, r.text)
    r = client.get(f"/v1/questions/{question_id}", headers=reader)
    check("deleted question -> 404", r.status_code == 404, r.text)
    check("404 body has request_id", "request_id" in r.json().get("error", {}), r.text)

    print(f"\n{'ALL CHECKS PASSED' if not failures else f'{len(failures)} CHECK(S) FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
