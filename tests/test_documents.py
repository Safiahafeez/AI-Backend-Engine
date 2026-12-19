"""Secure document upload."""

import hashlib
from pathlib import Path

import pytest

from tests.fakes import SAMPLE_DOC, upload


def test_upload_success(client, editor_h, reader_h, settings):
    response = upload(client, editor_h)
    assert response.status_code == 201
    body = response.json()
    assert body["original_filename"] == "guide.txt"
    assert body["size_bytes"] == len(SAMPLE_DOC)
    assert body["sha256"] == hashlib.sha256(SAMPLE_DOC).hexdigest()
    assert body["uploaded_by"] == "bob"
    assert "stored_filename" not in body  # server paths are never exposed

    listing = client.get("/v1/documents", headers=reader_h).json()
    assert listing["total"] == 1
    assert listing["items"][0]["id"] == body["id"]


def test_file_is_stored_under_a_random_server_generated_name(client, editor_h, settings):
    upload(client, editor_h, name="my report.txt")
    stored = list(Path(settings.upload_dir).iterdir())
    assert len(stored) == 1
    assert stored[0].name != "my report.txt"
    assert stored[0].suffix == ".txt"
    assert len(stored[0].stem) == 32  # uuid4 hex
    assert stored[0].read_bytes() == SAMPLE_DOC


@pytest.mark.parametrize(
    "evil_name, expected",
    [
        ("../../etc/passwd.txt", "passwd.txt"),
        ("..\\..\\windows\\system32\\evil.txt", "evil.txt"),
        ("/absolute/path/notes.md", "notes.md"),
        ("na<me>;|&$`.txt", "na_me______.txt"),
        ("...hidden.txt", "hidden.txt"),
    ],
)
def test_filenames_are_sanitised_and_cannot_escape_upload_dir(
    client, editor_h, settings, tmp_path, evil_name, expected
):
    response = upload(client, editor_h, name=evil_name)
    assert response.status_code == 201, response.text
    assert response.json()["original_filename"] == expected
    # nothing was written outside the upload directory
    upload_dir = Path(settings.upload_dir).resolve()
    assert all(p.resolve().parent == upload_dir for p in upload_dir.iterdir())
    assert not (tmp_path / "etc").exists()


@pytest.mark.parametrize("name", ["malware.exe", "script.sh", "page.html", "archive.zip", "noextension"])
def test_disallowed_extensions_are_rejected(client, editor_h, name):
    response = upload(client, editor_h, name=name)
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_file_type"


def test_double_extension_trick_is_rejected(client, editor_h):
    assert upload(client, editor_h, name="notes.txt.exe").status_code == 415


def test_disallowed_content_type_is_rejected(client, editor_h):
    response = upload(client, editor_h, content_type="application/x-msdownload")
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_content_type"


def test_binary_content_disguised_as_text_is_rejected(client, editor_h):
    response = upload(client, editor_h, content=b"MZ\x90\x00\x03\x00\x00\x00binary")
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_file_content"


def test_non_utf8_content_is_rejected(client, editor_h):
    assert upload(client, editor_h, content=b"\xff\xfe\xfa\xfb broken").status_code == 415


def test_oversized_file_is_rejected_and_not_stored(make_settings, make_app, editor_h):
    from fastapi.testclient import TestClient

    settings = make_settings(max_upload_bytes=1000)
    with TestClient(make_app(settings), raise_server_exceptions=False) as small:
        response = upload(small, editor_h, content=b"a" * 1001)
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "file_too_large"
        assert upload(small, editor_h, content=b"a" * 1000).status_code == 201
    assert len(list(Path(settings.upload_dir).iterdir())) == 1  # only the valid one


def test_empty_file_is_rejected(client, editor_h):
    response = upload(client, editor_h, content=b"")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "empty_file"


def test_missing_file_field_is_a_validation_error(client, editor_h):
    response = client.post("/v1/documents", headers=editor_h)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_upload_requires_authentication(client):
    assert upload(client, {}).status_code == 401


def test_uploaded_document_is_used_to_ground_answers(client, editor_h):
    upload(client, editor_h, name="facts.md", content=b"The office cat is called Mango.", content_type="text/markdown")
    answer = client.post("/v1/questions", headers=editor_h, json={"question": "What is the office cat called?"})
    assert answer.status_code == 201
    assert answer.json()["grounded"] is True
    assert "Mango" in answer.json()["answer"]
