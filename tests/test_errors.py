"""Standardised errors and request IDs."""

import re

import pytest
from fastapi.testclient import TestClient


def assert_standard_error(response, status, code):
    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    assert error["request_id"] == response.headers["x-request-id"]
    return error


def test_every_response_has_a_request_id(client):
    response = client.get("/health")
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["x-request-id"])


def test_valid_incoming_request_id_is_propagated(client, reader_h):
    response = client.get("/v1/questions", headers={**reader_h, "X-Request-ID": "trace-abc-12345"})
    assert response.headers["x-request-id"] == "trace-abc-12345"


def test_unsafe_incoming_request_id_is_replaced(client):
    response = client.get("/health", headers={"X-Request-ID": "bad id\twith spaces"})
    assert response.headers["x-request-id"] != "bad id\twith spaces"
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["x-request-id"])


def test_request_ids_are_unique(client):
    ids = {client.get("/health").headers["x-request-id"] for _ in range(5)}
    assert len(ids) == 5


def test_unknown_route_uses_standard_error(client):
    assert_standard_error(client.get("/v1/nope"), 404, "not_found")


def test_wrong_method_uses_standard_error(client):
    assert_standard_error(client.put("/v1/questions"), 405, "method_not_allowed")


def test_request_id_in_body_matches_incoming_header(client, reader_h):
    response = client.get("/v1/questions/9999", headers={**reader_h, "X-Request-ID": "my-trace-id-0001"})
    assert response.json()["error"]["request_id"] == "my-trace-id-0001"


def test_unexpected_exception_returns_generic_500_without_details(app):
    @app.get("/boom")
    def boom():
        raise ValueError("internal secret: password=hunter2 at /srv/app/db.py")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/boom")
    error = assert_standard_error(response, 500, "internal_error")
    assert error["message"] == "An unexpected error occurred."
    for leaked in ("hunter2", "/srv/app", "ValueError", "Traceback"):
        assert leaked not in response.text


@pytest.mark.parametrize("path", ["/docs", "/openapi.json"])
def test_swagger_documentation_is_served(client, path):
    assert client.get(path).status_code == 200


def test_openapi_documents_all_required_endpoints(client):
    paths = client.get("/openapi.json").json()["paths"]
    expected = {
        ("/health", "get"), ("/ready", "get"), ("/v1/auth/token", "post"),
        ("/v1/questions", "post"), ("/v1/questions", "get"),
        ("/v1/questions/{question_id}", "get"), ("/v1/questions/{question_id}", "delete"),
        ("/v1/documents", "post"), ("/v1/documents", "get"), ("/v1/reports", "post"),
        ("/v1/jobs/{job_id}", "get"), ("/v1/admin/cleanup", "post"), ("/v1/ask/stream", "post"),
    }
    actual = {(path, method) for path, ops in paths.items() for method in ops}
    assert expected <= actual
