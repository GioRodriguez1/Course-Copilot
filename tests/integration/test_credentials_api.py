"""The PAT management API: write-only, origin-checked, and never echoing the
token in a response, an error, or a log line.

Test tokens are built at runtime and kept short so the CI secret scan never
mistakes them for real GitLab PATs.
"""

import base64
import logging
import os

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.core.ingestion import repo_fetch
from app.core.secret_store import SecretStore
from app.database import get_db
from app.main import app
from app.models import Credential

URL = "/api/credentials/gitlab-pat"
TOKEN = "glpat-" + "ui-T0k-1"
OTHER = "glpat-" + "ui-T0k-2"


@pytest.fixture
def client(db, enqueued, registry):
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _put(client, token, **headers):
    return client.put(URL, json={"token": token}, headers=headers)


def _assert_no_token(response, *tokens):
    blob = response.text + "".join(f"{k}: {v}" for k, v in response.headers.items())
    for token in tokens:
        assert token not in blob
        assert base64.b64encode(token.encode()).decode() not in blob


# --- status / save / replace -------------------------------------------------


def test_status_is_missing_before_any_token(client):
    response = client.get(URL)
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "credential_ref": "gitlab-pat",
        "status": "missing",
        "updated_at": None,
        "message": body["message"],
    }
    assert "No GitLab token saved" in body["message"]
    assert response.headers["cache-control"] == "no-store"


def test_save_then_status_reports_configured_without_the_token(client, db):
    saved = _put(client, TOKEN)
    assert saved.status_code == 200
    assert saved.json()["status"] == "configured"
    assert saved.json()["updated_at"] is not None
    assert saved.headers["cache-control"] == "no-store"
    _assert_no_token(saved, TOKEN)

    status = client.get(URL)
    assert status.json()["status"] == "configured"
    _assert_no_token(status, TOKEN)
    # Stored encrypted, and readable through the SecretStore interface.
    assert SecretStore(db).get("gitlab-pat") == TOKEN
    assert TOKEN.encode() not in bytes(db.query(Credential).one().encrypted_value)


def test_replace_overwrites_the_single_stored_token(client, db):
    _put(client, TOKEN)
    replaced = _put(client, f"  {OTHER}\n")  # pasted with whitespace
    assert replaced.status_code == 200
    assert replaced.json()["status"] == "configured"
    _assert_no_token(replaced, TOKEN, OTHER)
    assert SecretStore(db).get("gitlab-pat") == OTHER
    assert db.query(Credential).count() == 1


def test_status_reports_unusable_when_the_key_changed(client, monkeypatch):
    _put(client, TOKEN)
    monkeypatch.setenv(
        "SECRET_STORE_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode()
    )
    get_settings.cache_clear()
    try:
        body = client.get(URL).json()
        assert body["status"] == "unusable"
        assert "Enter the token again" in body["message"]
        # Re-entering it fixes it.
        assert _put(client, OTHER).json()["status"] == "configured"
    finally:
        get_settings.cache_clear()


def test_saved_token_is_what_the_repo_fetch_path_uses(
    client, db, monkeypatch, tmp_path
):
    seen = []

    class Ok:
        returncode = 0
        stdout = stderr = ""

    def fake_run(cmd, **kwargs):
        seen.append(kwargs["env"])
        return Ok()

    _put(client, TOKEN)
    monkeypatch.setattr(repo_fetch.subprocess, "run", fake_run)
    monkeypatch.setenv("REPO_CLONE_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        repo_fetch.clone_or_pull(db, "https://git.example.edu/t/p.git", "gitlab-pat")
    finally:
        get_settings.cache_clear()
    header = seen[0]["GIT_CONFIG_VALUE_0"].removeprefix("Authorization: Basic ")
    assert base64.b64decode(header).decode() == f"oauth2:{TOKEN}"


# --- invalid input never echoes the token ------------------------------------


@pytest.mark.parametrize(
    "token, fragment",
    [
        ("", "empty"),
        ("   ", "empty"),
        ("glpat-ab\r\nX-Evil: 1", "control characters"),
        ("glpat-has space", "spaces"),
        ("glpat-" + "x" * 1100, "longer than"),
    ],
)
def test_invalid_tokens_are_rejected_without_echo(client, db, token, fragment):
    response = _put(client, token)
    assert response.status_code == 422
    assert fragment in response.json()["detail"]
    if token.strip():
        assert token.strip() not in response.text
        assert token.strip()[:12] not in response.text
    assert db.query(Credential).count() == 0


@pytest.mark.parametrize(
    "content, content_type, status",
    [
        ('{"token": "glpat-' + 'echo-me1"', "application/json", 422),  # bad JSON
        ('{"tok": "glpat-' + 'echo-me1"}', "application/json", 422),
        ('{"token": ["glpat-' + 'echo-me1"]}', "application/json", 422),
        ('["glpat-' + 'echo-me1"]', "application/json", 422),
        ('{"token": "glpat-' + 'echo-me1"}', "text/plain", 415),
        ("token=glpat-" + "echo-me1", "application/x-www-form-urlencoded", 415),
    ],
)
def test_malformed_bodies_are_rejected_without_echo(
    client, db, content, content_type, status
):
    response = client.put(URL, content=content, headers={"content-type": content_type})
    assert response.status_code == status
    assert "echo-me1" not in response.text
    assert db.query(Credential).count() == 0


def test_oversized_body_is_rejected(client, db):
    response = client.put(
        URL,
        content='{"token": "' + "a" * 5000 + '"}',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413
    assert db.query(Credential).count() == 0


# --- access control ----------------------------------------------------------


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:5173",
        "http://localhost:8000",
        "http://127.0.0.1:5173",
        "http://[::1]:5173",
        "http://localhost:3000",
    ],
)
def test_local_origins_may_save(client, origin):
    assert _put(client, TOKEN, origin=origin).status_code == 200


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "http://localhost.evil.example:5173",
        "http://127.0.0.1.nip.io:5173",  # DNS rebinding-style names
        "null",  # sandboxed iframes / file:// pages
        "file://",
    ],
)
def test_foreign_origins_are_refused_before_anything_is_stored(client, db, origin):
    response = _put(client, TOKEN, origin=origin)
    assert response.status_code == 403
    assert client.get(URL, headers={"origin": origin}).status_code == 403
    assert db.query(Credential).count() == 0
    _assert_no_token(response, TOKEN)


def test_foreign_origin_is_refused_even_with_a_malformed_body(client):
    """The origin check runs before the body is parsed."""
    response = client.put(
        URL, content="not json", headers={"origin": "https://evil.example"}
    )
    assert response.status_code == 403


def test_unknown_credential_refs_are_404(client, db):
    assert client.get("/api/credentials/aws-root").status_code == 404
    response = client.put("/api/credentials/other", json={"token": TOKEN}, headers={})
    assert response.status_code == 404
    assert db.query(Credential).count() == 0


def test_there_is_no_way_to_read_the_token_back(client):
    _put(client, TOKEN)
    for method in ("GET", "POST", "PATCH", "DELETE"):
        response = client.request(method, URL)
        _assert_no_token(response, TOKEN)
    assert client.post(URL).status_code == 405
    assert client.delete(URL).status_code == 405


def test_token_never_reaches_the_logs(client, caplog):
    caplog.set_level(logging.DEBUG)
    _put(client, TOKEN)
    _put(client, "glpat-" + "bad tok")  # rejected
    _put(client, OTHER, origin="https://evil.example")  # refused
    client.get(URL)
    for token in (TOKEN, OTHER, "glpat-bad tok"):
        assert token not in caplog.text
