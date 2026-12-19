"""POST /v1/ask/stream (Server-Sent Events)."""

import json

from fastapi.testclient import TestClient

from aiapi.providers import ProviderTimeout
from tests.fakes import REFUND_QUESTION, BrokenMidStreamProvider, FakeProvider


def parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


def test_stream_emits_meta_tokens_and_done_and_saves_the_answer(client, editor_h, reader_h, doc):
    response = client.post("/v1/ask/stream", headers=editor_h, json=REFUND_QUESTION)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")

    events = parse_sse(response.text)
    names = [name for name, _ in events]
    assert names[0] == "meta" and names[-1] == "done"
    assert names.count("token") == 3

    meta = events[0][1]
    assert meta["grounded"] is True
    assert meta["request_id"] == response.headers["x-request-id"]
    assert meta["sources"][0]["document_id"] == doc["id"]

    streamed = "".join(data["text"] for name, data in events if name == "token")
    assert streamed == "FAKE STREAMED ANSWER"

    saved = client.get(f"/v1/questions/{events[-1][1]['question_id']}", headers=reader_h).json()
    assert saved["answer"] == "FAKE STREAMED ANSWER"
    assert saved["created_by"] == "bob"


def test_stream_without_context_does_not_call_the_provider(client, editor_h, provider):
    events = parse_sse(
        client.post("/v1/ask/stream", headers=editor_h, json={"question": "Tell me about volcanoes"}).text
    )
    assert events[0][1]["grounded"] is False
    assert provider.calls == 0
    assert events[-1][0] == "done"


def test_stream_requires_editor_role_and_authentication(client, reader_h):
    assert client.post("/v1/ask/stream", json=REFUND_QUESTION).status_code == 401
    assert client.post("/v1/ask/stream", headers=reader_h, json=REFUND_QUESTION).status_code == 403


def test_stream_validates_the_body(client, editor_h):
    assert client.post("/v1/ask/stream", headers=editor_h, json={"question": "x"}).status_code == 422


def test_failure_before_first_token_is_a_proper_http_error_after_retries(
    make_settings, make_app, editor_h, doc_factory
):
    provider = FakeProvider([ProviderTimeout()] * 10)
    client = doc_factory(make_app(make_settings(provider_max_retries=2), provider))
    response = client.post("/v1/ask/stream", headers=editor_h, json=REFUND_QUESTION)
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "provider_timeout"
    assert provider.calls == 3


def test_stream_retries_before_first_token_then_succeeds(make_settings, make_app, editor_h, doc_factory):
    provider = FakeProvider([ProviderTimeout()])
    client = doc_factory(make_app(make_settings(), provider))
    response = client.post("/v1/ask/stream", headers=editor_h, json=REFUND_QUESTION)
    assert response.status_code == 200
    assert provider.calls == 2


def test_mid_stream_failure_emits_a_safe_error_event_and_saves_nothing(
    make_settings, make_app, editor_h, reader_h, doc_factory
):
    client = doc_factory(make_app(make_settings(), BrokenMidStreamProvider()))
    response = client.post("/v1/ask/stream", headers=editor_h, json=REFUND_QUESTION)
    assert response.status_code == 200  # the stream had already started
    events = parse_sse(response.text)
    assert [name for name, _ in events] == ["meta", "token", "error"]
    assert events[-1][1]["code"] == "provider_error"
    assert "secret" not in response.text
    assert client.get("/v1/questions", headers=reader_h).json()["total"] == 0
