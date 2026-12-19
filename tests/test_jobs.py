"""Background report jobs, idempotency and admin cleanup."""

from tests.fakes import REFUND_QUESTION, wait_for_job


def start(client, headers, body=None, key=None):
    extra = {"Idempotency-Key": key} if key else {}
    return client.post("/v1/reports", headers={**headers, **extra}, json=body)


def test_report_job_runs_to_completion(client, editor_h, reader_h, doc):
    client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION)

    response = start(client, editor_h, {"title": "Weekly", "max_items": 5})
    assert response.status_code == 202
    job = response.json()
    assert job["kind"] == "report"
    assert job["status"] in {"pending", "running", "completed"}

    finished = wait_for_job(client, reader_h, job["id"])
    assert finished["status"] == "completed"
    assert finished["completed_at"] is not None
    result = finished["result"]
    assert result["title"] == "Weekly"
    assert result["totals"] == {"questions": 1, "grounded_questions": 1, "documents": 1}
    assert result["recent_questions"][0]["question"] == REFUND_QUESTION["question"]
    assert "answer" in result["recent_questions"][0]
    assert result["documents"][0]["filename"] == "guide.txt"


def test_report_can_exclude_answers_and_works_without_a_body(client, editor_h, reader_h, doc):
    client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION)

    no_answers = wait_for_job(
        client, reader_h, start(client, editor_h, {"include_answers": False}).json()["id"]
    )
    assert "answer" not in no_answers["result"]["recent_questions"][0]

    default = start(client, editor_h)  # no body at all
    assert default.status_code == 202
    assert wait_for_job(client, reader_h, default.json()["id"])["result"]["title"] == "Activity report"


def test_unknown_job_is_404(client, reader_h):
    response = client.get("/v1/jobs/does-not-exist", headers=reader_h)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_job_status_requires_authentication(client):
    assert client.get("/v1/jobs/anything").status_code == 401


def test_report_validation(client, editor_h):
    assert start(client, editor_h, {"max_items": 0}).status_code == 422
    assert start(client, editor_h, {"max_items": 101}).status_code == 422
    assert start(client, editor_h, {"title": ""}).status_code == 422
    assert start(client, editor_h, {"unknown": 1}).status_code == 422


# ------------------------------------------------------------------ idempotency
def test_same_idempotency_key_returns_the_same_job(client, editor_h, reader_h):
    first = start(client, editor_h, {"title": "Q1"}, key="report-q1")
    second = start(client, editor_h, {"title": "Q1"}, key="report-q1")

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.headers["idempotency-replayed"] == "true"
    assert "idempotency-replayed" not in first.headers
    assert first.json()["id"] == second.json()["id"]
    assert second.json()["idempotency_key"] == "report-q1"

    wait_for_job(client, reader_h, first.json()["id"])
    third = start(client, editor_h, {"title": "Q1"}, key="report-q1")  # replay after completion
    assert third.status_code == 200
    assert third.json()["id"] == first.json()["id"]
    assert third.json()["status"] == "completed"


def test_same_key_with_different_body_is_a_conflict(client, editor_h):
    assert start(client, editor_h, {"title": "A"}, key="k-conflict").status_code == 202
    conflict = start(client, editor_h, {"title": "B"}, key="k-conflict")
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"


def test_requests_without_a_key_create_separate_jobs(client, editor_h):
    first = start(client, editor_h, {"title": "A"}).json()["id"]
    second = start(client, editor_h, {"title": "A"}).json()["id"]
    assert first != second


def test_idempotency_keys_are_scoped_per_user(client, editor_h, admin_h):
    mine = start(client, editor_h, {"title": "A"}, key="shared-key").json()
    theirs = start(client, admin_h, {"title": "A"}, key="shared-key")
    assert theirs.status_code == 202
    assert theirs.json()["id"] != mine["id"]


def test_invalid_idempotency_key_is_rejected(client, editor_h):
    assert start(client, editor_h, key="bad key with spaces").status_code == 422
    assert start(client, editor_h, key="x" * 129).status_code == 422


def test_idempotent_replay_does_not_run_the_job_twice(client, editor_h, reader_h, doc):
    first = start(client, editor_h, key="once").json()
    job = wait_for_job(client, reader_h, first["id"])
    for _ in range(3):
        start(client, editor_h, key="once")
    again = client.get(f"/v1/jobs/{first['id']}", headers=reader_h).json()
    assert again["result"]["generated_at"] == job["result"]["generated_at"]


def test_a_job_that_already_ran_is_not_executed_again(app, client, editor_h, reader_h):
    from aiapi import services

    job = wait_for_job(client, reader_h, start(client, editor_h).json()["id"])
    services.run_report_job(app.state.engine, job["id"])  # second execution attempt: no-op
    after = client.get(f"/v1/jobs/{job['id']}", headers=reader_h).json()
    assert after["result"]["generated_at"] == job["result"]["generated_at"]


def test_failed_job_is_reported_without_internal_details(client, editor_h, reader_h, monkeypatch):
    def explode(session, params):
        raise RuntimeError("secret stack detail: /srv/internal")

    monkeypatch.setattr("aiapi.services.build_report", explode)
    job = wait_for_job(client, reader_h, start(client, editor_h).json()["id"])
    assert job["status"] == "failed"
    assert job["error"] == "Report generation failed."
    assert job["result"] is None
    assert "secret" not in str(job)


# ------------------------------------------------------------------ admin cleanup
def test_cleanup_removes_finished_jobs_only(client, admin_h, editor_h, reader_h, monkeypatch):
    done = wait_for_job(client, reader_h, start(client, editor_h).json()["id"])
    assert done["status"] == "completed"

    # a job that never runs stays "pending" and must survive cleanup
    monkeypatch.setattr("aiapi.services.run_report_job", lambda engine, job_id: None)
    pending = start(client, editor_h).json()
    assert pending["status"] == "pending"

    response = client.post("/v1/admin/cleanup", headers=admin_h)
    assert response.status_code == 200
    assert response.json() == {"deleted": 1}
    assert client.get(f"/v1/jobs/{done['id']}", headers=reader_h).status_code == 404
    assert client.get(f"/v1/jobs/{pending['id']}", headers=reader_h).status_code == 200


def test_cleanup_respects_age_and_failed_flag(client, admin_h, editor_h, reader_h, monkeypatch):
    done = wait_for_job(client, reader_h, start(client, editor_h).json()["id"])

    recent = client.post("/v1/admin/cleanup", headers=admin_h, json={"older_than_minutes": 60})
    assert recent.json() == {"deleted": 0}  # finished moments ago
    assert client.get(f"/v1/jobs/{done['id']}", headers=reader_h).status_code == 200

    monkeypatch.setattr("aiapi.services.build_report", lambda s, p: 1 / 0)
    failed = wait_for_job(client, reader_h, start(client, editor_h).json()["id"])
    assert failed["status"] == "failed"
    assert client.post("/v1/admin/cleanup", headers=admin_h).json() == {"deleted": 1}  # only completed
    assert client.get(f"/v1/jobs/{failed['id']}", headers=reader_h).status_code == 200
    with_failed = client.post("/v1/admin/cleanup", headers=admin_h, json={"include_failed": True})
    assert with_failed.json() == {"deleted": 1}


def test_cleanup_validation(client, admin_h):
    assert client.post("/v1/admin/cleanup", headers=admin_h, json={"older_than_minutes": -1}).status_code == 422
    assert client.post("/v1/admin/cleanup", headers=admin_h, json={"bogus": True}).status_code == 422
