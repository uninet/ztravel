from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from ..config import Settings
from ..deps import current_settings, require_api_token, runtime_manager, session_owner
from ..runtime.manager import RuntimeManager
from ..services.session_store import (
    delete_session as delete_session_store,
    get_history,
    list_sessions,
)
from ..services.session_store import session_owner_of

router = APIRouter(
    prefix="/v1/sessions",
    tags=["history"],
    dependencies=[Depends(require_api_token)],
)


@router.get("")
async def sessions(
    namespace: str = "travel",
    settings: Settings = Depends(current_settings),
    owner: str | None = Depends(session_owner),
) -> list[dict[str, object]]:
    try:
        return list_sessions(settings, namespace, owner)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


@router.get("/{namespace}/{session_id}/history")
async def session_history(
    namespace: str,
    session_id: str,
    settings: Settings = Depends(current_settings),
    owner: str | None = Depends(session_owner),
) -> dict[str, object]:
    try:
        return get_history(settings, namespace, session_id, owner)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        ) from exc


@router.delete("/{namespace}/{session_id}")
async def delete_session(
    namespace: str,
    session_id: str,
    settings: Settings = Depends(current_settings),
    manager: RuntimeManager = Depends(runtime_manager),
    owner: str | None = Depends(session_owner),
) -> dict[str, bool]:
    try:
        # Ownership is checked before tearing down any in-memory worker.
        if owner is None:
            if settings.session_owner_required:
                raise PermissionError("X-Session-Owner is required")
        elif session_owner_of(settings, namespace, session_id) != owner:
            raise FileNotFoundError("session not found")
        # Close any active harness worker first so its files are not in use.
        await manager.close_session(namespace, session_id)
        deleted = delete_session_store(settings, namespace, session_id, owner)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except FileNotFoundError as exc:
        # Foreign-owned session: treated as nonexistent (matches history GET).
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        )
    return {"deleted": True}
