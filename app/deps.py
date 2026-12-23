from __future__ import annotations

import hmac
import re
import uuid

from fastapi import Depends, Header, HTTPException, status

from .config import Settings, get_settings
from .runtime.manager import RuntimeManager, get_runtime_manager


def current_settings() -> Settings:
    return get_settings()


def runtime_manager() -> RuntimeManager:
    return get_runtime_manager()


def require_api_token(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(current_settings),
) -> None:
    if settings.auth_disabled:
        return
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.removeprefix("Bearer ").strip()
    if not token or not hmac.compare_digest(token, settings.dsh_api_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def normalized_session_id(value: str | None) -> str:
    if value is None:
        return str(uuid.uuid4())
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="session_id must be a UUID",
        ) from exc


_OWNER_RE = re.compile(r"^[A-Za-z0-9_.:@|-]{1,128}$")


def session_owner(
    x_session_owner: str | None = Header(default=None, alias="X-Session-Owner"),
) -> str | None:
    """Optional caller-supplied session owner (user/tenant id).

    Used by multi-user deployments (for example a BFF fronting this API) to
    scope session history; when omitted, legacy single-tenant behaviour applies
    unless DSH_SESSION_OWNER_REQUIRED is enabled.
    """
    if x_session_owner is None:
        return None
    owner = x_session_owner.strip()
    if not owner or not _OWNER_RE.match(owner):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="X-Session-Owner must be 1-128 characters of [A-Za-z0-9_.:@|-]",
        )
    return owner
