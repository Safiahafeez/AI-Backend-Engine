import pytest
from fastapi.testclient import TestClient

from aiapi.config import Settings
from aiapi.deps import get_provider
from aiapi.main import create_app
from tests.fakes import (
    ADMIN_KEY,
    API_KEYS,
    EDITOR_KEY,
    READER_KEY,
    TEST_SECRET,
    FakeProvider,
    upload,
)


@pytest.fixture
def make_settings(tmp_path):
    def _make(**overrides) -> Settings:
        values = dict(
            _env_file=None,  # never read a developer's real .env during tests
            app_env="test",
            database_url=f"sqlite:///{tmp_path / 'test.db'}",
            upload_dir=str(tmp_path / "uploads"),
            jwt_secret=TEST_SECRET,
            api_keys=API_KEYS,
            ai_provider="mock",
            provider_backoff_seconds=0.0,  # retries without sleeping
            provider_max_retries=2,
            rate_limit_requests=10_000,
        )
        values.update(overrides)
        return Settings(**values)

    return _make


@pytest.fixture
def settings(make_settings) -> Settings:
    return make_settings()


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def make_app(provider):
    """Build an app whose AI provider is replaced via FastAPI dependency overrides."""

    def _make(settings: Settings, fake: FakeProvider | None = None):
        app = create_app(settings)
        chosen = fake or provider
        app.dependency_overrides[get_provider] = lambda: chosen
        return app

    return _make


@pytest.fixture
def app(settings, make_app):
    return make_app(settings)


@pytest.fixture
def client(app):
    # raise_server_exceptions=False: behave like a real server and return the 500 response
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture
def doc_factory():
    """Wrap a custom app in a TestClient that already has the sample document uploaded."""
    opened: list[TestClient] = []

    def _make(app) -> TestClient:
        test_client = TestClient(app, raise_server_exceptions=False)
        opened.append(test_client)
        response = upload(test_client, {"X-API-Key": EDITOR_KEY})
        assert response.status_code == 201, response.text
        return test_client

    yield _make
    for test_client in opened:
        test_client.close()


@pytest.fixture
def admin_h():
    return {"X-API-Key": ADMIN_KEY}


@pytest.fixture
def editor_h():
    return {"X-API-Key": EDITOR_KEY}


@pytest.fixture
def reader_h():
    return {"X-API-Key": READER_KEY}


@pytest.fixture
def doc(client, editor_h):
    """An uploaded sample document."""
    response = upload(client, editor_h)
    assert response.status_code == 201, response.text
    return response.json()
