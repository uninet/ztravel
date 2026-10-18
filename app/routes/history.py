from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from ..config import Settings
from ..deps import current_settings, require_api_token, runtime_manager
from ..runtime.manager import RuntimeManager
from ..services.session_store import (
    delete_session as delete_session_store,
    get_history,
    list_sessions,
)

router = APIRouter(
    prefix="/v1/sessions",
    tags=["history"],
    dependencies=[Depends(require_api_token)],
)


@router.get("")
async def sessions(
    namespace: str = "travel",
    settings: Settings = Depends(current_settings),
) -> list[dict[str, object]]:
    try:
        return list_sessions(settings, namespace)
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
) -> dict[str, object]:
    try:
        return get_history(settings, namespace, session_id)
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
) -> dict[str, bool]:
    # Close any active harness worker first so its files are not in use.
    await manager.close_session(namespace, session_id)
    try:
        deleted = delete_session_store(settings, namespace, session_id)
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
