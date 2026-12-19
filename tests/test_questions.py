from fastapi.testclient import TestClient

from aiapi.deps import get_provider
from aiapi.main import create_app
from tests.fakes import REFUND_QUESTION, FakeProvider


def test_ask_question_success_is_grounded_and_persisted(client, editor_h, doc, provider):
    response = client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION)
    assert response.status_code == 201
    body = response.json()
    assert body["grounded"] is True
    assert body["provider"] == "fake"
    assert body["answer"].startswith("FAKE ANSWER")
    assert body["created_by"] == "bob"
    assert body["sources"][0]["document_id"] == doc["id"]
    assert body["sources"][0]["filename"] == "guide.txt"
    assert provider.calls == 1


def test_get_list_and_delete_question(client, editor_h, reader_h, doc):
    created = client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION).json()
    qid = created["id"]

    assert client.get(f"/v1/questions/{qid}", headers=reader_h).json()["id"] == qid

    listing = client.get("/v1/questions", headers=reader_h).json()
    assert listing["total"] == 1
    assert listing["items"][0]["id"] == qid

    assert client.delete(f"/v1/questions/{qid}", headers=editor_h).status_code == 204
    assert client.get(f"/v1/questions/{qid}", headers=reader_h).status_code == 404
    assert client.delete(f"/v1/questions/{qid}", headers=editor_h).status_code == 404
    assert client.get("/v1/questions", headers=reader_h).json()["total"] == 0


def test_history_pagination_newest_first(client, editor_h, reader_h, doc):
    ids = [
        client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION).json()["id"]
        for _ in range(3)
    ]
    page = client.get("/v1/questions?limit=2&offset=0", headers=reader_h).json()
    assert page["total"] == 3
    assert [q["id"] for q in page["items"]] == [ids[2], ids[1]]
    second = client.get("/v1/questions?limit=2&offset=2", headers=reader_h).json()
    assert [q["id"] for q in second["items"]] == [ids[0]]


def test_unknown_question_returns_404_with_standard_error(client, reader_h):
    response = client.get("/v1/questions/9999", headers=reader_h)
    assert response.status_code == 404
    body = response.json()["error"]
    assert body["code"] == "not_found"
    assert body["request_id"] == response.headers["x-request-id"]


def test_question_without_matching_document_text_skips_provider(client, editor_h, doc, provider):
    response = client.post(
        "/v1/questions", headers=editor_h, json={"question": "Explain quantum chromodynamics"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["grounded"] is False
    assert body["sources"] == []
    assert body["provider"] == "none"
    assert provider.calls == 0


def test_question_without_any_documents_is_not_grounded(client, editor_h, provider):
    body = client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION).json()
    assert body["grounded"] is False
    assert provider.calls == 0


def test_question_can_target_a_single_document(client, editor_h, doc):
    ok = client.post(
        "/v1/questions", headers=editor_h, json={**REFUND_QUESTION, "document_id": doc["id"]}
    )
    assert ok.status_code == 201
    assert ok.json()["document_id"] == doc["id"]

    missing = client.post(
        "/v1/questions", headers=editor_h, json={**REFUND_QUESTION, "document_id": 4242}
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "document_not_found"


# ------------------------------------------------------------------ validation
def test_validation_error_shape(client, editor_h):
    response = client.post("/v1/questions", headers=editor_h, json={"question": "hi"})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["request_id"] == response.headers["x-request-id"]
    assert error["details"][0]["loc"] == ["body", "question"]
    assert "input" not in error["details"][0]  # submitted data is never echoed back


def test_validation_rejects_missing_unknown_and_bad_fields(client, editor_h):
    assert client.post("/v1/questions", headers=editor_h, json={}).status_code == 422
    assert client.post("/v1/questions", headers=editor_h, content=b"not json").status_code == 422
    too_long = {"question": "x" * 2001}
    assert client.post("/v1/questions", headers=editor_h, json=too_long).status_code == 422
    extra = {**REFUND_QUESTION, "admin": True}
    assert client.post("/v1/questions", headers=editor_h, json=extra).status_code == 422
    bad_doc = {**REFUND_QUESTION, "document_id": 0}
    assert client.post("/v1/questions", headers=editor_h, json=bad_doc).status_code == 422


def test_validation_of_query_and_path_parameters(client, reader_h):
    assert client.get("/v1/questions?limit=0", headers=reader_h).status_code == 422
    assert client.get("/v1/questions?limit=101", headers=reader_h).status_code == 422
    assert client.get("/v1/questions?offset=-1", headers=reader_h).status_code == 422
    assert client.get("/v1/questions/abc", headers=reader_h).status_code == 422


# ------------------------------------------------------------------ persistence
def test_data_persists_across_application_restarts(settings, editor_h, reader_h):
    """Create data with one app instance, read it back with a brand-new one (same SQLite file)."""
    first_app = create_app(settings)
    first_app.dependency_overrides[get_provider] = lambda: FakeProvider()
    with TestClient(first_app) as first:
        assert first.post(
            "/v1/documents",
            headers=editor_h,
            files={"file": ("guide.txt", b"Refund policy: 30 days refund.", "text/plain")},
        ).status_code == 201
        created = first.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION).json()

    second_app = create_app(settings)  # simulates a restart
    with TestClient(second_app) as second:
        again = second.get(f"/v1/questions/{created['id']}", headers=reader_h)
        assert again.status_code == 200
        assert again.json()["answer"] == created["answer"]
        assert second.get("/v1/documents", headers=reader_h).json()["total"] == 1
