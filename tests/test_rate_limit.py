from fastapi.testclient import TestClient

from aiapi.security import RateLimiter, client_identity
from tests.fakes import ADMIN_KEY, READER_KEY


def test_exceeding_the_limit_returns_429(make_settings, make_app):
    app = make_app(make_settings(rate_limit_requests=3, rate_limit_window_seconds=60))
    headers = {"X-API-Key": READER_KEY}
    with TestClient(app) as client:
        for _ in range(3):
            assert client.get("/v1/questions", headers=headers).status_code == 200
        blocked = client.get("/v1/questions", headers=headers)

    assert blocked.status_code == 429
    error = blocked.json()["error"]
    assert error["code"] == "rate_limited"
    assert error["request_id"] == blocked.headers["x-request-id"]
    assert int(blocked.headers["retry-after"]) >= 1
    assert blocked.headers["x-ratelimit-remaining"] == "0"


def test_rate_limit_headers_on_normal_responses(make_settings, make_app):
    app = make_app(make_settings(rate_limit_requests=5))
    with TestClient(app) as client:
        response = client.get("/v1/questions", headers={"X-API-Key": READER_KEY})
    assert response.headers["x-ratelimit-limit"] == "5"
    assert response.headers["x-ratelimit-remaining"] == "4"


def test_limit_is_per_credential(make_settings, make_app):
    app = make_app(make_settings(rate_limit_requests=2))
    with TestClient(app) as client:
        for _ in range(2):
            client.get("/v1/questions", headers={"X-API-Key": READER_KEY})
        assert client.get("/v1/questions", headers={"X-API-Key": READER_KEY}).status_code == 429
        assert client.get("/v1/questions", headers={"X-API-Key": ADMIN_KEY}).status_code == 200


def test_unauthenticated_requests_are_limited_too(make_settings, make_app):
    app = make_app(make_settings(rate_limit_requests=2))
    with TestClient(app) as client:
        assert client.get("/v1/questions").status_code == 401
        assert client.get("/v1/questions").status_code == 401
        assert client.get("/v1/questions").status_code == 429


def test_health_and_ready_are_not_rate_limited(make_settings, make_app):
    app = make_app(make_settings(rate_limit_requests=1))
    with TestClient(app) as client:
        for _ in range(5):
            assert client.get("/health").status_code == 200
            assert client.get("/ready").status_code == 200


def test_rate_limiting_can_be_disabled(make_settings, make_app):
    app = make_app(make_settings(rate_limit_enabled=False, rate_limit_requests=1))
    with TestClient(app) as client:
        for _ in range(5):
            assert client.get("/v1/questions", headers={"X-API-Key": READER_KEY}).status_code == 200


# ------------------------------------------------------------------ unit tests
def test_sliding_window_recovers_after_the_window():
    now = [1000.0]
    limiter = RateLimiter(limit=2, window_seconds=60, clock=lambda: now[0])
    assert limiter.check("k").allowed
    assert limiter.check("k").allowed
    denied = limiter.check("k")
    assert not denied.allowed and denied.retry_after >= 59
    now[0] += 61
    assert limiter.check("k").allowed


def test_limiter_keys_are_independent():
    limiter = RateLimiter(limit=1, window_seconds=60)
    assert limiter.check("a").allowed
    assert not limiter.check("a").allowed
    assert limiter.check("b").allowed


def test_identity_never_contains_the_raw_credential():
    identity = client_identity(None, "super-secret-key", "1.2.3.4")
    assert "super-secret-key" not in identity
    assert client_identity(None, None, "1.2.3.4") == "ip:1.2.3.4"
