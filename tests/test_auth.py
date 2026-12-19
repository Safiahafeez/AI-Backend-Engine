from datetime import timedelta

import jwt
import pytest

from aiapi.security import JWT_ISSUER, create_access_token
from tests.fakes import ADMIN_KEY, EDITOR_KEY, READER_KEY, TEST_SECRET


@pytest.mark.parametrize(
    "key, role", [(ADMIN_KEY, "admin"), (EDITOR_KEY, "editor"), (READER_KEY, "reader")]
)
def test_token_issued_for_each_role(client, key, role):
    response = client.post("/v1/auth/token", headers={"X-API-Key": key})
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == role
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 30 * 60
    claims = jwt.decode(body["access_token"], TEST_SECRET, algorithms=["HS256"], issuer=JWT_ISSUER)
    assert claims["role"] == role


def test_token_rejects_invalid_api_key(client):
    response = client.post("/v1/auth/token", headers={"X-API-Key": "definitely-wrong"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


def test_token_requires_api_key(client):
    response = client.post("/v1/auth/token")
    assert response.status_code == 401


def test_jwt_grants_access(client):
    token = client.post("/v1/auth/token", headers={"X-API-Key": READER_KEY}).json()["access_token"]
    response = client.get("/v1/questions", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200


def test_api_key_grants_access(client, reader_h):
    assert client.get("/v1/questions", headers=reader_h).status_code == 200


def test_missing_credentials_is_401(client):
    response = client.get("/v1/questions")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"
    assert response.headers["www-authenticate"] == "Bearer"


def test_invalid_api_key_on_endpoint_is_401(client):
    response = client.get("/v1/questions", headers={"X-API-Key": "nope-nope-nope"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


def test_expired_jwt_is_rejected(client, settings):
    token, _ = create_access_token(settings, "alice", "admin", expires_delta=timedelta(seconds=-30))
    response = client.get("/v1/questions", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "token_expired"


@pytest.mark.parametrize("bad_token", ["garbage", "a.b.c", ""])
def test_malformed_jwt_is_rejected(client, bad_token):
    response = client.get("/v1/questions", headers={"Authorization": f"Bearer {bad_token}"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] in {"invalid_token", "not_authenticated"}


def test_jwt_signed_with_wrong_secret_is_rejected(client, settings):
    forged = jwt.encode(
        {"sub": "mallory", "role": "admin", "iss": JWT_ISSUER, "exp": 9999999999},
        "some-other-secret-some-other-secret-xx",
        algorithm="HS256",
    )
    response = client.get("/v1/questions", headers={"Authorization": f"Bearer {forged}"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"


def test_tampered_jwt_payload_is_rejected(client, settings):
    token, _ = create_access_token(settings, "carol", "reader")
    header, payload, signature = token.split(".")
    forged_payload = jwt.utils.base64url_encode(
        b'{"sub":"carol","role":"admin","iss":"%s","exp":9999999999}' % JWT_ISSUER.encode()
    ).decode()
    response = client.get(
        "/v1/questions", headers={"Authorization": f"Bearer {header}.{forged_payload}.{signature}"}
    )
    assert response.status_code == 401


def test_unsigned_alg_none_token_is_rejected(client):
    unsigned = jwt.encode(
        {"sub": "mallory", "role": "admin", "iss": JWT_ISSUER, "exp": 9999999999}, None, algorithm="none"
    )
    response = client.get("/v1/questions", headers={"Authorization": f"Bearer {unsigned}"})
    assert response.status_code == 401


def test_jwt_with_wrong_issuer_is_rejected(client):
    token = jwt.encode(
        {"sub": "alice", "role": "admin", "iss": "someone-else", "exp": 9999999999},
        TEST_SECRET,
        algorithm="HS256",
    )
    response = client.get("/v1/questions", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_jwt_with_unknown_role_is_rejected(client):
    token = jwt.encode(
        {"sub": "alice", "role": "superuser", "iss": JWT_ISSUER, "exp": 9999999999},
        TEST_SECRET,
        algorithm="HS256",
    )
    response = client.get("/v1/questions", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_invalid_jwt_does_not_fall_back_to_valid_api_key(client):
    headers = {"Authorization": "Bearer garbage", "X-API-Key": ADMIN_KEY}
    assert client.get("/v1/questions", headers=headers).status_code == 401
