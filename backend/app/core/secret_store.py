"""SecretStore — secure credential storage for GitLab Personal Access Tokens.

The repo-fetch path (app/core/ingestion/repo_fetch.py) calls `get()` for any
repo resource that carries a `credential_ref`. A single stored PAT
(credential_ref="gitlab-pat") is enough: GitLab PATs are account-scoped.

Design
------
Cipher: AES-256-GCM (`cryptography`'s AESGCM), an authenticated scheme, so a
tampered or swapped ciphertext fails to decrypt instead of decrypting to
garbage. Every save draws a fresh random 96-bit nonce. The credential_ref is
bound in as associated data: a row's ciphertext copied onto another row
does not decrypt. The `credentials.encrypted_value` column holds

    version (1 byte) || nonce (12 bytes) || ciphertext + GCM tag

so no migration is needed, and the format can change later behind a new
version byte.

Key: 32 random bytes that never touch the database or the Git repo.
  1. SECRET_STORE_KEY (base64), if set in the environment / .env (which is
     gitignored). An optional override, e.g. to pin the key across volume
     resets.
  2. Otherwise SECRET_STORE_KEY_FILE (default /data/secrets/secret_store.key),
     generated on first use, mode 0600, in the `secrets` Docker volume that
     docker-compose mounts into BOTH backend and worker (the worker decrypts
     what the backend saved). The volume is separate from the MySQL volume,
     the repo clones and the bind-mounted source tree.
  The file fallback makes the store work with zero configuration — a fresh
  .env from .env.template needs no key.

Threat model: this protects the PAT in database dumps/backups, in anything
grepped from the persisted state, and in an accidentally shared DB or
config file. It does not protect against someone with root on the host, who
can read both volumes; a user-typed passphrase would, but then the worker
could not fetch repos unattended. For a local single-user app that trade is
deliberate.

The token itself is never logged, never placed in an exception message,
and never stored anywhere but as ciphertext.
"""

import base64
import binascii
import os
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Credential

_FORMAT_V1 = b"\x01"
_NONCE_BYTES = 12
_KEY_BYTES = 32
_AAD_PREFIX = b"course-copilot/secret-store/v1:"
MAX_TOKEN_CHARS = 1024
MAX_REF_CHARS = 64  # credentials.credential_ref is String(64)

_GENERATE_HINT = (
    'generate one with: python -c "import base64, os; '
    'print(base64.urlsafe_b64encode(os.urandom(32)).decode())"'
)


class CredentialError(RuntimeError):
    """A credential problem the user can fix. Messages never contain secrets
    and are shown on the resource in the UI (ingest_error)."""


class CredentialMissing(CredentialError):
    """No token is stored under the requested credential_ref."""


class CredentialUnusable(CredentialError):
    """A token is stored but can't be used: it doesn't decrypt with the
    current key, or the key itself is missing or malformed."""


class SecretStore:
    def __init__(self, db: Session) -> None:
        self.db = db

    def save(self, credential_ref: str, token: str) -> None:
        """Encrypt and store `token` under `credential_ref`, replacing any
        token already stored there."""
        ref = _check_ref(credential_ref)
        token = _check_token(token)
        blob = _encrypt(_load_key(), ref, token)
        row = self.db.query(Credential).filter_by(credential_ref=ref).one_or_none()
        if row is None:
            self.db.add(Credential(credential_ref=ref, encrypted_value=blob))
        else:
            row.encrypted_value = blob
        self.db.commit()

    def get(self, credential_ref: str) -> str:
        """Return the decrypted token stored under `credential_ref`.

        Raises CredentialMissing if none is stored, CredentialUnusable if it
        can't be decrypted.
        """
        ref = _check_ref(credential_ref)
        row = self.db.query(Credential).filter_by(credential_ref=ref).one_or_none()
        if row is None or not row.encrypted_value:
            raise CredentialMissing(
                f"No GitLab personal access token is stored for {ref!r}. "
                "Add one in Course Copilot's settings (a GitLab PAT with the "
                "read_repository scope), then re-ingest this resource."
            )
        return _decrypt(_load_key(), ref, bytes(row.encrypted_value))


# --- validation --------------------------------------------------------------


def _check_ref(credential_ref: str) -> str:
    if not isinstance(credential_ref, str) or not credential_ref.strip():
        raise ValueError("credential_ref must be a non-empty string")
    ref = credential_ref.strip()
    if len(ref) > MAX_REF_CHARS:
        raise ValueError(f"credential_ref must be at most {MAX_REF_CHARS} characters")
    return ref


def _check_token(token: str) -> str:
    # Messages here deliberately never include the token.
    if not isinstance(token, str):
        raise ValueError("the token must be a string")
    token = token.strip()
    if not token:
        raise ValueError("the token is empty")
    if len(token) > MAX_TOKEN_CHARS:
        raise ValueError(f"the token is longer than {MAX_TOKEN_CHARS} characters")
    # The token ends up in an HTTP header: control characters (CR/LF above
    # all) could inject extra headers, and no real PAT contains them.
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in token) or " " in token:
        raise ValueError("the token contains spaces or control characters")
    return token


# --- crypto ------------------------------------------------------------------


def _aad(ref: str) -> bytes:
    return _AAD_PREFIX + ref.encode()


def _encrypt(key: bytes, ref: str, token: str) -> bytes:
    nonce = os.urandom(_NONCE_BYTES)
    return _FORMAT_V1 + nonce + AESGCM(key).encrypt(nonce, token.encode(), _aad(ref))


def _decrypt(key: bytes, ref: str, blob: bytes) -> str:
    unusable = CredentialUnusable(
        f"The stored GitLab token for {ref!r} can't be decrypted with the "
        "current encryption key (the key was changed or the secrets volume "
        "was reset). Enter the token again in Course Copilot's settings to "
        "replace it."
    )
    if len(blob) <= 1 + _NONCE_BYTES or blob[:1] != _FORMAT_V1:
        raise unusable
    nonce, ciphertext = blob[1 : 1 + _NONCE_BYTES], blob[1 + _NONCE_BYTES :]
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, _aad(ref)).decode()
    except (InvalidTag, UnicodeDecodeError):
        raise unusable from None


# --- key management ----------------------------------------------------------


def _load_key() -> bytes:
    settings = get_settings()
    if settings.secret_store_key:
        return _decode_key(settings.secret_store_key, "SECRET_STORE_KEY")
    return _load_or_create_key_file(Path(settings.secret_store_key_file))


def _decode_key(text: str, where: str) -> bytes:
    raw = text.strip()
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != _KEY_BYTES:
        # Never echo the key material itself.
        raise CredentialUnusable(
            f"The secret-store key in {where} is malformed: it must be "
            f"{_KEY_BYTES} random bytes, base64-encoded; {_GENERATE_HINT}"
        )
    return key


def _load_or_create_key_file(path: Path) -> bytes:
    if not path.exists():
        _create_key_file(path)
    try:
        text = path.read_text()
    except OSError as exc:
        raise CredentialUnusable(
            f"The secret-store key file {path} can't be read ({exc.strerror}). "
            "Check the `secrets` volume is mounted into the backend and worker."
        ) from None
    return _decode_key(text, str(path))


def _create_key_file(path: Path) -> None:
    """Write a new random key to `path`, atomically and readable only by us.

    Backend and worker may both get here at once: the key is written to a
    private temp file and hard-linked into place, which fails if the other
    process already linked its key there — then we use theirs. A reader
    never sees a half-written file.
    """
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as f:
                f.write(base64.urlsafe_b64encode(os.urandom(_KEY_BYTES)).decode())
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass  # another process won the race; its key is the key
        finally:
            tmp.unlink(missing_ok=True)
    except OSError as exc:
        raise CredentialUnusable(
            f"Can't create the secret-store key file {path} ({exc.strerror}). "
            "Mount the `secrets` volume (see docker-compose.yml) or set "
            f"SECRET_STORE_KEY in .env; {_GENERATE_HINT}"
        ) from None
