"""SecretStore encryption at rest, replacement, key management and errors.

Test tokens stay short (and are built at runtime) so the CI secret scan
never mistakes them for real GitLab PATs.
"""

import base64
import logging
import os
import stat

import pytest

from app.config import get_settings
from app.core import secret_store as ss
from app.core.secret_store import (
    CredentialError,
    CredentialMissing,
    CredentialUnusable,
    SecretStore,
)
from app.models import Credential

TOKEN = "glpat-" + "t0k3n-A1"
OTHER = "glpat-" + "t0k3n-B2"


def _new_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


@pytest.fixture
def use_key(monkeypatch):
    """Switch the store's key for the rest of the test: use_key(key=…) sets
    SECRET_STORE_KEY; use_key(file=…) clears it so the key file is used."""

    def _use(key: str | None = None, file=None):
        # Empty (rather than unset) also overrides a SECRET_STORE_KEY in .env.
        monkeypatch.setenv("SECRET_STORE_KEY", key or "")
        if file is not None:
            monkeypatch.setenv("SECRET_STORE_KEY_FILE", str(file))
        get_settings.cache_clear()

    yield _use
    get_settings.cache_clear()


def _forms(token: str) -> list[bytes]:
    """Ways a careless store might leave the token readable at rest."""
    raw = token.encode()
    return [
        raw,
        raw[::-1],
        base64.b64encode(raw),
        base64.urlsafe_b64encode(raw),
        base64.b64encode(b"oauth2:" + raw),
        raw.hex().encode(),
    ]


def _row(db, ref="gitlab-pat") -> Credential:
    db.expire_all()
    return db.query(Credential).filter_by(credential_ref=ref).one()


# --- encryption at rest ------------------------------------------------------


def test_database_row_holds_ciphertext_only(db):
    SecretStore(db).save("gitlab-pat", TOKEN)
    blob = bytes(_row(db).encrypted_value)
    for form in _forms(TOKEN):
        assert form not in blob
    # version byte + 12-byte nonce + ciphertext (same length as token) + 16-byte tag
    assert blob[:1] == b"\x01"
    assert len(blob) == 1 + 12 + len(TOKEN) + 16


def test_raw_database_bytes_never_contain_the_token(db):
    """Read the row straight from SQL, below the ORM."""
    from sqlalchemy import text

    SecretStore(db).save("gitlab-pat", TOKEN)
    dumped = b"".join(
        bytes(v) if isinstance(v, bytes | memoryview) else str(v).encode()
        for row in db.execute(text("SELECT * FROM credentials")).fetchall()
        for v in row
    )
    for form in _forms(TOKEN):
        assert form not in dumped


def test_each_save_uses_a_fresh_nonce(db):
    store = SecretStore(db)
    store.save("gitlab-pat", TOKEN)
    first = bytes(_row(db).encrypted_value)
    store.save("gitlab-pat", TOKEN)
    second = bytes(_row(db).encrypted_value)
    assert first != second
    assert first[1:13] != second[1:13]
    assert store.get("gitlab-pat") == TOKEN


# --- save / get / replace ----------------------------------------------------


def test_replacing_a_token_overwrites_the_single_row(db):
    store = SecretStore(db)
    store.save("gitlab-pat", TOKEN)
    store.save("gitlab-pat", OTHER)
    assert store.get("gitlab-pat") == OTHER
    assert db.query(Credential).count() == 1
    blob = bytes(_row(db).encrypted_value)
    for form in _forms(TOKEN) + _forms(OTHER):
        assert form not in blob


def test_separate_refs_are_independent(db):
    store = SecretStore(db)
    store.save("gitlab-pat", TOKEN)
    store.save("other-host", OTHER)
    assert store.get("gitlab-pat") == TOKEN
    assert store.get("other-host") == OTHER


def test_surrounding_whitespace_from_a_paste_is_stripped(db):
    store = SecretStore(db)
    store.save(" gitlab-pat ", f"  {TOKEN}\n")
    assert store.get("gitlab-pat") == TOKEN


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "glpat-abc\r\nX-Injected: yes",  # header injection into git's extraHeader
        "glpat-abc\x00def",
        "two words",
        "x" * 2000,
        None,
        12345,
    ],
)
def test_unusable_tokens_are_refused_without_echoing_them(db, bad):
    with pytest.raises(ValueError) as exc:
        SecretStore(db).save("gitlab-pat", bad)
    if isinstance(bad, str) and bad.strip():
        assert bad.strip() not in str(exc.value)
    assert db.query(Credential).count() == 0


@pytest.mark.parametrize("ref", ["", "  ", None, "r" * 65])
def test_bad_credential_refs_are_refused(db, ref):
    with pytest.raises(ValueError):
        SecretStore(db).save(ref, TOKEN)


# --- missing / unusable ------------------------------------------------------


def test_missing_token_is_an_actionable_error(db):
    with pytest.raises(CredentialMissing) as exc:
        SecretStore(db).get("gitlab-pat")
    message = str(exc.value)
    assert "No GitLab personal access token is stored for 'gitlab-pat'" in message
    assert "read_repository" in message
    assert isinstance(exc.value, CredentialError)
    assert isinstance(exc.value, RuntimeError)


def test_row_without_ciphertext_counts_as_missing(db):
    db.add(Credential(credential_ref="gitlab-pat", encrypted_value=None))
    db.commit()
    with pytest.raises(CredentialMissing):
        SecretStore(db).get("gitlab-pat")


def test_changed_key_makes_the_token_unusable_with_a_clear_fix(db, use_key):
    use_key(_new_key())
    SecretStore(db).save("gitlab-pat", TOKEN)
    use_key(_new_key())
    with pytest.raises(CredentialUnusable) as exc:
        SecretStore(db).get("gitlab-pat")
    assert "Enter the token again" in str(exc.value)
    assert TOKEN not in str(exc.value)
    # Replacing the token under the new key fixes it.
    SecretStore(db).save("gitlab-pat", OTHER)
    assert SecretStore(db).get("gitlab-pat") == OTHER


@pytest.mark.parametrize("position", [0, 5, 20, -1])
def test_tampered_ciphertext_is_rejected(db, position):
    SecretStore(db).save("gitlab-pat", TOKEN)
    row = _row(db)
    blob = bytearray(row.encrypted_value)
    blob[position] ^= 0x01
    row.encrypted_value = bytes(blob)
    db.commit()
    with pytest.raises(CredentialUnusable):
        SecretStore(db).get("gitlab-pat")


@pytest.mark.parametrize("blob", [b"", b"\x01", b"\x01" + b"\x00" * 12, b"junk"])
def test_truncated_or_foreign_blobs_are_rejected(db, blob):
    db.add(Credential(credential_ref="gitlab-pat", encrypted_value=blob or b"\x00"))
    db.commit()
    with pytest.raises(CredentialUnusable):
        SecretStore(db).get("gitlab-pat")


def test_ciphertext_is_bound_to_its_credential_ref(db):
    """Copying one row's ciphertext onto another row does not decrypt."""
    store = SecretStore(db)
    store.save("gitlab-pat", TOKEN)
    store.save("decoy", OTHER)
    _row(db, "decoy").encrypted_value = bytes(_row(db).encrypted_value)
    db.commit()
    with pytest.raises(CredentialUnusable):
        store.get("decoy")


# --- key management ----------------------------------------------------------


def test_key_file_is_generated_once_private_and_shared(db, use_key, tmp_path):
    key_file = tmp_path / "secrets" / "secret_store.key"
    use_key(file=key_file)
    assert not key_file.exists()

    SecretStore(db).save("gitlab-pat", TOKEN)
    assert key_file.exists()
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    first_key = key_file.read_text()
    assert len(base64.urlsafe_b64decode(first_key.strip())) == 32
    for form in _forms(TOKEN):
        assert form not in key_file.read_bytes()

    # Another process (the worker) loads the same file and can decrypt.
    get_settings.cache_clear()
    assert SecretStore(db).get("gitlab-pat") == TOKEN
    assert key_file.read_text() == first_key
    # No temp files are left behind.
    assert [p.name for p in key_file.parent.iterdir()] == ["secret_store.key"]


def test_existing_key_file_is_never_overwritten(use_key, tmp_path):
    """The losing side of a backend/worker race keeps the winner's key."""
    key_file = tmp_path / "secret_store.key"
    winner = _new_key()
    key_file.write_text(winner)
    ss._create_key_file(key_file)
    assert key_file.read_text() == winner
    assert [p.name for p in tmp_path.iterdir()] == ["secret_store.key"]


def test_env_key_takes_precedence_over_the_file(db, use_key, tmp_path):
    key_file = tmp_path / "secret_store.key"
    use_key(key=_new_key(), file=key_file)
    SecretStore(db).save("gitlab-pat", TOKEN)
    assert not key_file.exists()


@pytest.mark.parametrize("bad_key", ["short", "!!!not-base64!!!", _new_key()[:20]])
def test_malformed_env_key_is_reported_without_echoing_it(db, use_key, bad_key):
    use_key(key=bad_key)
    with pytest.raises(CredentialUnusable) as exc:
        SecretStore(db).save("gitlab-pat", TOKEN)
    assert "SECRET_STORE_KEY is malformed" in str(exc.value)
    assert bad_key not in str(exc.value)


def test_unwritable_key_location_is_an_actionable_error(db, use_key, tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    use_key(file=blocker / "secret_store.key")
    with pytest.raises(CredentialUnusable) as exc:
        SecretStore(db).save("gitlab-pat", TOKEN)
    assert "secrets" in str(exc.value) and "SECRET_STORE_KEY" in str(exc.value)
    assert db.query(Credential).count() == 0


# --- never in logs or exceptions ---------------------------------------------


def test_token_never_reaches_logs_or_error_text(db, use_key, caplog):
    caplog.set_level(logging.DEBUG)
    store = SecretStore(db)
    store.save("gitlab-pat", TOKEN)
    store.get("gitlab-pat")
    use_key(_new_key())
    with pytest.raises(CredentialUnusable) as exc:
        store.get("gitlab-pat")
    text = caplog.text + str(exc.value) + repr(exc.value)
    for form in _forms(TOKEN):
        assert form.decode() not in text
