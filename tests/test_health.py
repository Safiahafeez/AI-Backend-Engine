from fastapi.testclient import TestClient
from sqlalchemy import create_engine


def test_health_ok(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_ready_ok(client):
    response = client.get("/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"] == {"database": "ok", "storage": "ok", "config": "ok"}


def test_ready_returns_503_when_database_unreachable(app):
    app.state.engine = create_engine("sqlite:////nonexistent-dir-xyz/db.sqlite")
    with TestClient(app, raise_server_exceptions=False) as broken:
        response = broken.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"] == "fail"
    assert "nonexistent" not in response.text  # no internal paths leaked


def test_ready_fails_in_production_with_default_secret(make_settings, make_app):
    from aiapi.config import INSECURE_DEFAULT_SECRET

    app = make_app(make_settings(app_env="production", jwt_secret=INSECURE_DEFAULT_SECRET))
    with TestClient(app) as test_client:
        response = test_client.get("/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["config"] == "fail"


def test_ready_fails_when_real_provider_has_no_key(make_settings, make_app):
    app = make_app(make_settings(ai_provider="openai", ai_api_key=""))
    with TestClient(app) as test_client:
        assert test_client.get("/ready").status_code == 503
