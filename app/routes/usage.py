from __future__ import annotations

from fastapi import APIRouter, Depends

from ..config import Settings
from ..deps import current_settings, require_api_token
from ..services.usage import usage_summary

router = APIRouter(
    prefix="/v1/usage",
    tags=["usage"],
    dependencies=[Depends(require_api_token)],
)


@router.get("/summary")
async def get_usage_summary(
    settings: Settings = Depends(current_settings),
) -> dict[str, object]:
    return usage_summary(settings)
