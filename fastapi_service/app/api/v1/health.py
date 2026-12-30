from fastapi import APIRouter

from app.api.deps import SettingsDep
from app.core.exceptions import ok

router = APIRouter(tags=["health"])


@router.get("/health")
async def health(settings: SettingsDep) -> dict:
	return ok({"status": "ok", "service": settings.app_name})
