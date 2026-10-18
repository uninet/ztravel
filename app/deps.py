from __future__ import annotations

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
    if not token or token != settings.dsh_api_token:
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
