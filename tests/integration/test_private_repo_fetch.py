"""Private repo fetching with a token from the encrypted SecretStore.

The first group runs real `git` against a local repository: the stored PAT
is decrypted and handed to git as an auth header (spied on its way to the
subprocess), the clone and pull succeed through the full ingestion path,
and the token is found nowhere at rest afterwards. The second group fakes
git's output to check how credential failures are reported.
"""

import base64
import logging
import subprocess
from pathlib import Path

import pytest

from app.config import get_settings
from app.core.ingestion import repo_fetch
from app.core.ingestion.service import ingest_resource
from app.core.secret_store import CredentialMissing, CredentialUnusable, SecretStore
from app.models import Credential, Resource
from tests.conftest import FakeLlm

TOKEN = "glpat-" + "fetch-T0k"


def _git(*args, cwd):
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def clone_dir(tmp_path, monkeypatch):
    target = tmp_path / "clones"
    monkeypatch.setenv("REPO_CLONE_DIR", str(target))
    get_settings.cache_clear()
    yield target
    get_settings.cache_clear()


@pytest.fixture
def origin(tmp_path):
    """A small repository standing in for a private GitLab project."""
    src = tmp_path / "origin"
    src.mkdir()
    _git("init", "-q", "-b", "main", cwd=src)
    (src / "README.md").write_text("# Team project\nMilestone 1 done.\n")
    (src / "main.py").write_text("print('hello')\n")
    _git("add", ".", cwd=src)
    _git("commit", "-q", "-m", "Initial commit", cwd=src)
    return src


@pytest.fixture
def git_spy(monkeypatch):
    """Record each git command and its environment, then really run it."""
    calls = []
    real_run = subprocess.run

    def spy(cmd, **kwargs):
        calls.append((list(cmd), dict(kwargs.get("env") or {})))
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(repo_fetch.subprocess, "run", spy)
    return calls


def _private_resource(db, origin: Path) -> Resource:
    resource = Resource(
        kind="repo",
        locator=origin.as_uri(),
        credential_ref="gitlab-pat",
        ingest_status="pending",
    )
    db.add(resource)
    db.commit()
    return resource


def _classifier():
    return FakeLlm(
        {
            "Classification": {
                "tags": ["project-code"],
                "lecture_number": None,
                "date": None,
                "reasoning": "test",
            }
        }
    )


def _all_bytes_under(root: Path) -> bytes:
    return b"".join(p.read_bytes() for p in root.rglob("*") if p.is_file())


def test_private_repo_clones_and_pulls_with_the_stored_token(
    db, registry, enqueued, origin, clone_dir, git_spy, caplog
):
    caplog.set_level(logging.DEBUG)
    SecretStore(db).save("gitlab-pat", TOKEN)
    resource = _private_resource(db, origin)

    result = ingest_resource(db, _classifier(), resource.id)
    assert result.ingest_status == "ready", result.ingest_error
    assert {i.path for i in result.items} == {"README.md", "main.py"}

    # git got the decrypted token as a Basic-auth header, via env only.
    clone_cmd, env = next(c for c in git_spy if c[0][:2] == ["git", "clone"])
    assert TOKEN not in " ".join(clone_cmd)
    assert env["GIT_CONFIG_KEY_0"] == "http.extraHeader"
    header = env["GIT_CONFIG_VALUE_0"].removeprefix("Authorization: Basic ")
    assert base64.b64decode(header).decode() == f"oauth2:{TOKEN}"
    assert env["GIT_TERMINAL_PROMPT"] == "0"

    # A new commit upstream arrives on re-ingest through an authenticated pull.
    (origin / "PLAN.md").write_text("# Plan\n")
    _git("add", ".", cwd=origin)
    _git("commit", "-q", "-m", "Add plan", cwd=origin)
    git_spy.clear()
    result = ingest_resource(db, _classifier(), resource.id)
    assert result.ingest_status == "ready", result.ingest_error
    assert "PLAN.md" in {i.path for i in result.items}
    pull_cmd, env = next(c for c in git_spy if "pull" in c[0])
    assert env["GIT_CONFIG_VALUE_0"].startswith("Authorization: Basic ")

    # The token is nowhere at rest: not in the clone (.git/config included),
    # not in the credentials table, not in the logs.
    clone = repo_fetch.local_clone_path(origin.as_uri())
    assert (clone / ".git" / "config").exists()
    on_disk = _all_bytes_under(clone)
    stored = bytes(db.query(Credential).one().encrypted_value)
    for blob in (on_disk, stored, caplog.text.encode()):
        assert TOKEN.encode() not in blob
        assert base64.b64encode(f"oauth2:{TOKEN}".encode()) not in blob


def test_replaced_token_is_the_one_git_receives(
    db, registry, enqueued, origin, clone_dir, git_spy
):
    store = SecretStore(db)
    store.save("gitlab-pat", "glpat-" + "old-T0k")
    store.save("gitlab-pat", TOKEN)
    resource = _private_resource(db, origin)

    assert ingest_resource(db, _classifier(), resource.id).ingest_status == "ready"
    _, env = git_spy[0]
    header = env["GIT_CONFIG_VALUE_0"].removeprefix("Authorization: Basic ")
    assert base64.b64decode(header).decode() == f"oauth2:{TOKEN}"


def test_missing_token_stops_before_git_runs(db, origin, clone_dir, git_spy):
    with pytest.raises(CredentialMissing, match="No GitLab personal access token"):
        repo_fetch.clone_or_pull(db, origin.as_uri(), "gitlab-pat")
    assert git_spy == []
    assert not clone_dir.exists()


def test_public_repo_still_clones_anonymously(db, origin, clone_dir, git_spy):
    dest = repo_fetch.clone_or_pull(db, origin.as_uri(), None)
    assert (dest / "README.md").exists()
    _, env = git_spy[0]
    assert "GIT_CONFIG_VALUE_0" not in env
    assert db.query(Credential).count() == 0


# --- reported failures (git output faked) ------------------------------------


class _Failed:
    def __init__(self, stderr):
        self.returncode = 128
        self.stdout = ""
        self.stderr = stderr


def _fake_git(monkeypatch, stderr):
    monkeypatch.setattr(repo_fetch.subprocess, "run", lambda cmd, **kw: _Failed(stderr))


@pytest.mark.parametrize(
    "stderr",
    [
        "remote: HTTP Basic: Access denied\nfatal: Authentication failed for "
        "'https://git.example.edu/team/private.git/'",
        "fatal: unable to access 'https://git.example.edu/team/private.git/': "
        "The requested URL returned error: 403",
    ],
)
def test_rejected_token_says_to_replace_it(db, clone_dir, monkeypatch, stderr):
    SecretStore(db).save("gitlab-pat", TOKEN)
    _fake_git(monkeypatch, stderr)
    with pytest.raises(CredentialUnusable) as exc:
        repo_fetch.clone_or_pull(
            db, "https://git.example.edu/team/private.git", "gitlab-pat"
        )
    message = str(exc.value)
    assert "rejected the stored personal access token" in message
    assert "read_repository" in message and "Replace it" in message
    assert TOKEN not in message


def test_rejected_token_shows_up_on_the_resource(db, clone_dir, monkeypatch):
    SecretStore(db).save("gitlab-pat", TOKEN)
    _fake_git(monkeypatch, "fatal: Authentication failed for 'https://x/y.git/'")
    resource = Resource(
        kind="repo",
        locator="https://git.example.edu/team/private.git",
        credential_ref="gitlab-pat",
        ingest_status="pending",
    )
    db.add(resource)
    db.commit()
    result = ingest_resource(db, FakeLlm({}), resource.id)
    assert result.ingest_status == "error"
    assert "rejected the stored personal access token" in result.ingest_error
    assert TOKEN not in result.ingest_error


def test_private_repo_added_as_public_suggests_adding_a_token(
    db, clone_dir, monkeypatch
):
    _fake_git(
        monkeypatch,
        "fatal: could not read Username for 'https://git.example.edu': "
        "terminal prompts disabled",
    )
    with pytest.raises(CredentialUnusable, match="probably private"):
        repo_fetch.clone_or_pull(db, "https://git.example.edu/team/private.git", None)


def test_other_git_errors_are_scrubbed_of_the_token(db, clone_dir, monkeypatch):
    SecretStore(db).save("gitlab-pat", TOKEN)
    basic = base64.b64encode(f"oauth2:{TOKEN}".encode()).decode()
    _fake_git(
        monkeypatch,
        f"fatal: repository 'https://oauth2:{TOKEN}@git.example.edu/x.git/' "
        f"not found (header Basic {basic})",
    )
    with pytest.raises(RuntimeError) as exc:
        repo_fetch.clone_or_pull(db, "https://git.example.edu/x.git", "gitlab-pat")
    assert not isinstance(exc.value, CredentialUnusable)
    assert TOKEN not in str(exc.value) and basic not in str(exc.value)
    assert "***" in str(exc.value)
