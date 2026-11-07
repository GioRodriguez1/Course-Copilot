"""SecretStore round-trips through its interface, and the repo path surfaces
credential problems cleanly.

The first two tests replace the starter's stub checks (which asserted
NotImplementedError) with the same checks against the real implementation.
Encryption details are covered in test_secret_store_crypto.py.
"""

from app.core.ingestion.service import ingest_resource
from app.core.secret_store import SecretStore
from app.models import Resource
from tests.conftest import FakeLlm


def test_secret_store_round_trips_through_its_interface(db):
    store = SecretStore(db)
    store.save("gitlab-pat", "glpat-example")
    assert store.get("gitlab-pat") == "glpat-example"
    # A fresh store (another request, or the worker) reads the same token.
    assert SecretStore(db).get("gitlab-pat") == "glpat-example"


def test_private_repo_ingestion_without_a_token_reports_an_actionable_error(db):
    resource = Resource(
        kind="repo",
        locator="https://git.doit.wisc.edu/example/team-repo.git",
        credential_ref="gitlab-pat",
        ingest_status="pending",
    )
    db.add(resource)
    db.commit()

    result = ingest_resource(db, FakeLlm({}), resource.id)
    assert result.ingest_status == "error"
    assert "No GitLab personal access token is stored" in result.ingest_error
    assert "settings" in result.ingest_error


def test_public_repo_clones_anonymously_without_secret_store(db, monkeypatch, tmp_path):
    """A repo with no credential_ref never touches SecretStore (whose stub
    would raise) and clones with the plain URL — public repos work in the
    starter."""
    from app.core.ingestion import repo_fetch

    commands = []

    class FakeCompleted:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kwargs):
        commands.append(cmd)
        return FakeCompleted()

    monkeypatch.setattr(repo_fetch.subprocess, "run", fake_run)
    monkeypatch.setenv("REPO_CLONE_DIR", str(tmp_path))
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        dest = repo_fetch.clone_or_pull(
            db, "https://gitlab.com/example/public-repo.git", None
        )
        assert commands[0][:2] == ["git", "clone"]
        assert commands[0][2] == "https://gitlab.com/example/public-repo.git"
        assert "oauth2" not in commands[0][2]
        assert str(dest).startswith(str(tmp_path))
    finally:
        get_settings.cache_clear()


def test_private_clone_never_puts_the_token_in_the_url_or_argv(
    db, monkeypatch, tmp_path
):
    """Git saves the clone URL in .git/config, so a token in the URL would
    sit on disk in plaintext. The token travels as a header via env only."""
    from app.core.ingestion import repo_fetch

    seen = []

    class FakeCompleted:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kwargs):
        seen.append((cmd, kwargs.get("env") or {}))
        return FakeCompleted()

    class StubStore:
        def __init__(self, db):
            pass

        def get(self, ref):
            return "glpat-SECRET-123"

    monkeypatch.setattr(repo_fetch.subprocess, "run", fake_run)
    monkeypatch.setattr(repo_fetch, "SecretStore", StubStore)
    monkeypatch.setenv("REPO_CLONE_DIR", str(tmp_path))
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        repo_fetch.clone_or_pull(
            db, "https://git.example.edu/team/private.git", "gitlab-pat"
        )
        cmd, env = seen[0]
        assert "glpat-SECRET-123" not in " ".join(cmd)
        assert cmd[2] == "https://git.example.edu/team/private.git"
        assert env["GIT_CONFIG_KEY_0"] == "http.extraHeader"
        assert env["GIT_CONFIG_VALUE_0"].startswith("Authorization: Basic ")
    finally:
        get_settings.cache_clear()
