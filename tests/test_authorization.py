"""Role matrix: reader < editor < admin."""

import pytest

from tests.fakes import REFUND_QUESTION, upload


@pytest.fixture
def seeded(client, editor_h, doc):
    """A document plus one question, so GET/DELETE targets exist."""
    question = client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION)
    assert question.status_code == 201
    return {"document": doc, "question": question.json()}


def test_reader_can_read_but_not_write(client, reader_h, seeded):
    qid = seeded["question"]["id"]
    assert client.get("/v1/questions", headers=reader_h).status_code == 200
    assert client.get(f"/v1/questions/{qid}", headers=reader_h).status_code == 200
    assert client.get("/v1/documents", headers=reader_h).status_code == 200

    assert client.post("/v1/questions", headers=reader_h, json=REFUND_QUESTION).status_code == 403
    assert client.delete(f"/v1/questions/{qid}", headers=reader_h).status_code == 403
    assert upload(client, reader_h).status_code == 403
    assert client.post("/v1/reports", headers=reader_h).status_code == 403
    assert client.post("/v1/ask/stream", headers=reader_h, json=REFUND_QUESTION).status_code == 403
    assert client.post("/v1/admin/cleanup", headers=reader_h).status_code == 403


def test_forbidden_response_uses_standard_error_shape(client, reader_h):
    response = client.post("/v1/questions", headers=reader_h, json=REFUND_QUESTION)
    body = response.json()["error"]
    assert body["code"] == "forbidden"
    assert body["request_id"] == response.headers["x-request-id"]


def test_editor_can_write_but_not_administer(client, editor_h, seeded):
    assert client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION).status_code == 201
    assert upload(client, editor_h, name="two.txt").status_code == 201
    assert client.post("/v1/reports", headers=editor_h).status_code == 202
    assert client.delete(f"/v1/questions/{seeded['question']['id']}", headers=editor_h).status_code == 204
    assert client.post("/v1/admin/cleanup", headers=editor_h).status_code == 403


def test_admin_can_do_everything(client, admin_h, seeded):
    assert client.post("/v1/questions", headers=admin_h, json=REFUND_QUESTION).status_code == 201
    assert upload(client, admin_h, name="admin.txt").status_code == 201
    assert client.post("/v1/reports", headers=admin_h).status_code == 202
    assert client.post("/v1/admin/cleanup", headers=admin_h).status_code == 200
    assert client.delete(f"/v1/questions/{seeded['question']['id']}", headers=admin_h).status_code == 204


def test_role_in_jwt_is_enforced(client, reader_h):
    from tests.fakes import READER_KEY

    token = client.post("/v1/auth/token", headers={"X-API-Key": READER_KEY}).json()["access_token"]
    response = client.post(
        "/v1/questions", headers={"Authorization": f"Bearer {token}"}, json=REFUND_QUESTION
    )
    assert response.status_code == 403
