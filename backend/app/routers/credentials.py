"""Write-only management of the GitLab PAT stored in SecretStore.

    GET /api/credentials/gitlab-pat  -> is a token configured (and usable)?
    PUT /api/credentials/gitlab-pat  -> save or replace it: {"token": "..."}

No endpoint ever returns the token or any part of it; the browser can set
it but never read it back.

Access control. Course Copilot is a local, single-user app with no login, so
these routes defend against the realistic remote attacker — a web page open
in the same browser. Such a page can fire requests at localhost; it must not
be able to replace the PAT. So:

- a request that carries an `Origin` header (every browser PUT does) is
  refused unless that origin is a loopback host or one of CORS_ORIGINS;
  that also defeats DNS rebinding, where the Origin is the attacker's name;
- the PUT must be `Content-Type: application/json`, which a cross-site page
  can't send without a CORS preflight the app won't grant;
- responses are `Cache-Control: no-store`.
Requests with no Origin at all (curl, tests, other local tools) are allowed:
anything that can make them already runs on this machine.

Errors are written here, never derived from the request: FastAPI's default
422 response echoes the rejected input, which would echo a token.
"""

import json
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.secret_store import (
    CredentialMissing,
    CredentialUnusable,
    SecretStore,
)
from app.database import get_db
from app.models import Credential
from app.schemas.api import CredentialStatus

router = APIRouter(prefix="/api", tags=["credentials"])

# The only credential the app uses (repo resources reference it by this
# name). Anything else is a 404: no general-purpose secret API.
MANAGED_REFS = {"gitlab-pat"}
MAX_BODY_BYTES = 4096
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _check_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is None:
        return
    allowed = {o.strip().rstrip("/") for o in get_settings().cors_origins.split(",")}
    if origin.rstrip("/") in allowed:
        return
    try:
        parts = urlsplit(origin)
        loopback = (
            parts.scheme in ("http", "https") and parts.hostname in _LOOPBACK_HOSTS
        )
    except ValueError:
        loopback = False
    if loopback:
        return
    raise HTTPException(
        403, "credentials can only be managed from Course Copilot itself"
    )


def _check_ref(credential_ref: str) -> str:
    if credential_ref not in MANAGED_REFS:
        raise HTTPException(404, "unknown credential")
    return credential_ref


async def _token_from_body(request: Request) -> str:
    """The token from a JSON body, parsed by hand so no error echoes it."""
    content_type = request.headers.get("content-type", "")
    if content_type.split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, 'send the token as JSON: {"token": "..."}')
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(413, "request body too large")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(422, "request body is not valid JSON") from None
    token = body.get("token") if isinstance(body, dict) else None
    if not isinstance(token, str):
        raise HTTPException(422, "body must be a JSON object with a string 'token'")
    return token


def _status(db: Session, ref: str) -> CredentialStatus:
    row = db.query(Credential).filter_by(credential_ref=ref).one_or_none()
    updated_at = (row.updated_at or row.created_at) if row is not None else None
    try:
        SecretStore(db).get(ref)  # decrypt to prove it's usable; value discarded
    except CredentialMissing:
        return CredentialStatus(
            credential_ref=ref,
            status="missing",
            updated_at=None,
            message="No GitLab token saved. Private repos can't be fetched "
            "until you add one.",
        )
    except CredentialUnusable as exc:
        return CredentialStatus(
            credential_ref=ref,
            status="unusable",
            updated_at=updated_at,
            message=str(exc),
        )
    return CredentialStatus(
        credential_ref=ref,
        status="configured",
        updated_at=updated_at,
        message="A GitLab token is saved (encrypted). Private repos use it.",
    )


# Decorator-level dependencies run before the endpoint's own parameters, so
# a foreign origin is refused before the body is even read.
@router.get("/credentials/{credential_ref}", dependencies=[Depends(_check_origin)])
def credential_status(
    credential_ref: str,
    response: Response,
    db: Session = Depends(get_db),
) -> CredentialStatus:
    response.headers["Cache-Control"] = "no-store"
    return _status(db, _check_ref(credential_ref))


@router.put("/credentials/{credential_ref}", dependencies=[Depends(_check_origin)])
def save_credential(
    credential_ref: str,
    response: Response,
    token: str = Depends(_token_from_body),
    db: Session = Depends(get_db),
) -> CredentialStatus:
    ref = _check_ref(credential_ref)
    response.headers["Cache-Control"] = "no-store"
    try:
        SecretStore(db).save(ref, token)
    except ValueError as exc:
        # SecretStore's validation messages never include the token.
        raise HTTPException(422, f"That token can't be used: {exc}.") from None
    except CredentialUnusable as exc:
        raise HTTPException(500, str(exc)) from None
    return _status(db, ref)
