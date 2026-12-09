from fastapi import APIRouter

from messaging.routers.conversations import router as conversations_router
from messaging.routers.messages import router as messages_router
from messaging.routers.websocket import router as ws_router

from messaging.routers.case_messages import router as case_messages_router

messaging_router = APIRouter()
messaging_router.include_router(case_messages_router)
messaging_router.include_router(conversations_router)
messaging_router.include_router(messages_router)
messaging_router.include_router(ws_router)

__all__ = [
    "messaging_router",
    "conversations_router",
    "messages_router",
    "ws_router",
]
