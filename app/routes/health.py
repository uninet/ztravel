from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status

from ..config import Settings
from ..deps import current_settings
from ..services import metrics
from ..services.breaker import get_breaker

router = APIRouter(tags=["health"])


def _writable(path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-probe"
        probe.write_text("", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics() -> Response:
    return Response(
        content=metrics.registry.render(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@router.get("/authz")
async def authz(settings: Settings = Depends(current_settings)) -> dict[str, bool]:
    return {"auth_required": not settings.auth_disabled}


@router.get("/readyz")
async def readyz(settings: Settings = Depends(current_settings)) -> dict[str, object]:
    checks = {
        "api_token_configured": settings.auth_disabled or bool(settings.dsh_api_token),
        "deepseek_api_key_configured": bool(settings.deepseek_api_key),
        "dsh_home_writable": _writable(settings.dsh_home),
        "workspace_writable": _writable(settings.dsh_workspace),
        "travel_skill_present": settings.travel_skill_dir.is_dir(),
        "travel_patch_present": settings.travel_patch.is_file(),
        "harness_available": get_breaker().state != "open",
    }
    if not all(checks.values()):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"ready": False, "checks": checks},
        )
    return {"ready": True, "checks": checks}
