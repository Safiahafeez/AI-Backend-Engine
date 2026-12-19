"""Provider timeout / retry / crash handling (API level and provider level)."""

import json

import httpx
import pytest

from aiapi.providers import (
    ContextChunk,
    OpenAICompatibleProvider,
    ProviderRejected,
    ProviderTimeout,
    ProviderUnavailable,
    call_with_retries,
)
from tests.fakes import REFUND_QUESTION, FakeProvider

CONTEXT = [ContextChunk(document_id=1, filename="guide.txt", text="Refund within 30 days.", score=1)]


# ============================================================ API level (FakeProvider override)
def test_timeout_then_success_is_retried(make_settings, make_app, editor_h, doc_factory):
    provider = FakeProvider([ProviderTimeout(), ProviderTimeout()])
    client = doc_factory(make_app(make_settings(provider_max_retries=2), provider))
    response = client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION)
    assert response.status_code == 201
    assert provider.calls == 3  # 2 failures + 1 success


def test_persistent_timeout_returns_504_after_all_retries(make_settings, make_app, editor_h, doc_factory):
    provider = FakeProvider([ProviderTimeout()] * 10)
    client = doc_factory(make_app(make_settings(provider_max_retries=2), provider))
    response = client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION)
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "provider_timeout"
    assert provider.calls == 3


def test_retries_can_be_disabled(make_settings, make_app, editor_h, doc_factory):
    provider = FakeProvider([ProviderTimeout()] * 5)
    client = doc_factory(make_app(make_settings(provider_max_retries=0), provider))
    assert client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION).status_code == 504
    assert provider.calls == 1


def test_unavailable_provider_returns_503(make_settings, make_app, editor_h, doc_factory):
    provider = FakeProvider([ProviderUnavailable()] * 10)
    client = doc_factory(make_app(make_settings(), provider))
    response = client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "provider_unavailable"


def test_rejected_request_is_not_retried(make_settings, make_app, editor_h, doc_factory):
    provider = FakeProvider([ProviderRejected("401 from upstream")] * 5)
    client = doc_factory(make_app(make_settings(), provider))
    response = client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION)
    assert response.status_code == 502
    assert provider.calls == 1


def test_provider_crash_does_not_leak_internal_details(make_settings, make_app, editor_h, doc_factory):
    secret = "db-password=hunter2 /srv/internal/path"
    provider = FakeProvider([RuntimeError(secret)] * 5)
    client = doc_factory(make_app(make_settings(), provider))
    response = client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION)
    assert response.status_code == 502
    body = response.json()
    assert body["error"]["code"] == "provider_error"
    assert body["error"]["request_id"] == response.headers["x-request-id"]
    assert "hunter2" not in response.text
    assert "/srv/internal" not in response.text
    assert "RuntimeError" not in response.text
    assert "Traceback" not in response.text


def test_failed_provider_call_stores_nothing(make_settings, make_app, editor_h, reader_h, doc_factory):
    client = doc_factory(make_app(make_settings(), FakeProvider([RuntimeError("boom")])))
    assert client.post("/v1/questions", headers=editor_h, json=REFUND_QUESTION).status_code == 502
    assert client.get("/v1/questions", headers=reader_h).json()["total"] == 0


# ============================================================ unit: call_with_retries
def test_backoff_is_exponential_and_capped():
    sleeps: list[float] = []
    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] < 4:
            raise ProviderUnavailable()
        return "ok"

    assert call_with_retries(flaky, max_retries=3, backoff=0.1, sleep=sleeps.append) == "ok"
    assert sleeps == [0.1, 0.2, 0.4]


def test_non_retryable_error_raised_immediately():
    sleeps: list[float] = []

    def rejected():
        raise ProviderRejected()

    with pytest.raises(ProviderRejected):
        call_with_retries(rejected, max_retries=3, backoff=0.1, sleep=sleeps.append)
    assert sleeps == []


# ============================================================ unit: OpenAICompatibleProvider (mock HTTP)
def make_provider(handler) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        base_url="https://llm.example/v1",
        api_key="sk-test",
        model="test-model",
        timeout=1,
        transport=httpx.MockTransport(handler),
    )


def test_openai_provider_success_and_request_shape():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "30 days"}}]})

    assert make_provider(handler).generate("refund?", CONTEXT) == "30 days"
    assert seen["url"] == "https://llm.example/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"]["model"] == "test-model"
    user_message = seen["body"]["messages"][1]["content"]
    assert "Refund within 30 days." in user_message and "refund?" in user_message


@pytest.mark.parametrize(
    "status, expected",
    [(500, ProviderUnavailable), (503, ProviderUnavailable), (429, ProviderUnavailable),
     (408, ProviderTimeout), (401, ProviderRejected), (400, ProviderRejected)],
)
def test_openai_provider_maps_http_errors(status, expected):
    provider = make_provider(lambda request: httpx.Response(status, json={"error": "x"}))
    with pytest.raises(expected):
        provider.generate("q", CONTEXT)


def test_openai_provider_maps_network_timeout():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ProviderTimeout):
        make_provider(handler).generate("q", CONTEXT)


def test_openai_provider_maps_connection_error():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ProviderUnavailable):
        make_provider(handler).generate("q", CONTEXT)


def test_openai_provider_rejects_malformed_response():
    provider = make_provider(lambda request: httpx.Response(200, json={"unexpected": True}))
    with pytest.raises(ProviderRejected):
        provider.generate("q", CONTEXT)


def test_openai_provider_streams_tokens():
    body = (
        'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
        'data: {"choices":[{"delta":{}}]}\n\n'
        "data: [DONE]\n\n"
    )
    provider = make_provider(
        lambda request: httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
    )
    assert list(provider.stream("q", CONTEXT)) == ["Hel", "lo"]


def test_openai_provider_stream_http_error():
    provider = make_provider(lambda request: httpx.Response(500))
    with pytest.raises(ProviderUnavailable):
        list(provider.stream("q", CONTEXT))
