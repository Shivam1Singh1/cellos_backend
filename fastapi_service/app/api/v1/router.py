from fastapi import APIRouter

from app.api.v1 import dashboard, auth, health, hub, pmo

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(dashboard.router)
api_router.include_router(hub.router)
api_router.include_router(pmo.router)
