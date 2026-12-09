from fastapi import APIRouter

from system.routers.audit import router as audit_router

system_router = APIRouter()
system_router.include_router(audit_router)

__all__ = [
    "system_router",
    "audit_router",
]
