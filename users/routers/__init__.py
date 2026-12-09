from fastapi import APIRouter

from users.routers.auth import auth_router
from users.routers.lawyer_profile import router as lawyer_profile_router
from users.routers.invitations import router as invitations_router
from users.routers.users import users_router as _user_endpoints_router

# Unified root router for the entire users package
users_router = APIRouter()
users_router.include_router(auth_router)
users_router.include_router(lawyer_profile_router)
users_router.include_router(invitations_router)
users_router.include_router(_user_endpoints_router)

__all__ = [
    "users_router",
    "auth_router",
]
