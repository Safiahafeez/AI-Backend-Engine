"""Test doubles and helpers."""

import time
from collections.abc import Iterator
from typing import Optional

from aiapi.providers import AIProvider, ContextChunk

ADMIN_KEY = "test-admin-key-0001"
EDITOR_KEY = "test-editor-key-0002"
READER_KEY = "test-reader-key-0003"
API_KEYS = f"alice:{ADMIN_KEY}:admin,bob:{EDITOR_KEY}:editor,carol:{READER_KEY}:reader"
TEST_SECRET = "test-secret-test-secret-test-secret-32chars"

SAMPLE_DOC = (
    b"Orbit Docs is a document assistant.\n\n"
    b"Refund policy: customers may request a refund within 30 days of purchase.\n\n"
    b"Support hours are Monday to Friday, 9am to 5pm Pakistan time.\n"
)
REFUND_QUESTION = {"question": "What is the refund policy?"}


class FakeProvider(AIProvider):
    """Scriptable provider: each call pops the next item; exceptions are raised, others ignored."""

    name = "fake"

    def __init__(self, script: Optional[list] = None) -> None:
        self.script = list(script or [])
        self.calls = 0

    def _step(self) -> None:
        self.calls += 1
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, BaseException):
                raise item

    def generate(self, question: str, context: list[ContextChunk]) -> str:
        self._step()
        return "FAKE ANSWER: " + " ".join(context[0].text.split())[:60]

    def stream(self, question: str, context: list[ContextChunk]) -> Iterator[str]:
        self._step()
        yield from ["FAKE ", "STREAMED ", "ANSWER"]


class BrokenMidStreamProvider(FakeProvider):
    def stream(self, question: str, context: list[ContextChunk]) -> Iterator[str]:
        yield "partial "
        raise RuntimeError("secret internal stream failure")


def upload(client, headers, name="guide.txt", content=SAMPLE_DOC, content_type="text/plain"):
    return client.post(
        "/v1/documents", headers=headers, files={"file": (name, content, content_type)}
    )


def wait_for_job(client, headers, job_id, timeout=5.0):
    deadline = time.time() + timeout
    while True:
        job = client.get(f"/v1/jobs/{job_id}", headers=headers).json()
        if job["status"] in ("completed", "failed") or time.time() > deadline:
            return job
        time.sleep(0.05)
