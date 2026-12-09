from collections import defaultdict
import json
from typing import Any
from uuid import UUID

from fastapi import WebSocket


class ConnectionManager:
    """Manages real-time WebSocket connections across active conversation threads."""

    def __init__(self) -> None:
        # conversation_id -> set of active WebSockets
        self._conversations: dict[UUID, set[WebSocket]] = defaultdict(set)
        # user_id -> set of active WebSockets (across all tabs/devices)
        self._users: dict[UUID, set[WebSocket]] = defaultdict(set)
        # websocket -> (conversation_id, user_id)
        self._socket_meta: dict[WebSocket, tuple[UUID, UUID]] = {}

    async def connect(
        self,
        websocket: WebSocket,
        conversation_id: UUID,
        user_id: UUID,
    ) -> None:
        """Accepts and registers a new WebSocket connection."""
        await websocket.accept()
        self._conversations[conversation_id].add(websocket)
        self._users[user_id].add(websocket)
        self._socket_meta[websocket] = (conversation_id, user_id)

    def disconnect(self, websocket: WebSocket) -> None:
        """Cleans up a disconnected WebSocket connection."""
        if websocket in self._socket_meta:
            conversation_id, user_id = self._socket_meta.pop(websocket)
            self._conversations[conversation_id].discard(websocket)
            if not self._conversations[conversation_id]:
                self._conversations.pop(conversation_id, None)

            self._users[user_id].discard(websocket)
            if not self._users[user_id]:
                self._users.pop(user_id, None)

    async def _authorized_socket(self, websocket: WebSocket) -> bool:
        # Re-check with a fresh session before every delivery, including sockets
        # opened before a lawyer was reassigned. Fail closed on database outages.
        from includes.utils.database import db_adapter
        from messaging.access import require_conversation_access
        from users.models.users import User
        meta = self._socket_meta.get(websocket)
        if not meta:
            return False
        try:
            async with db_adapter.session_factory() as db:
                user = await db.get(User, meta[1])
                if user is None:
                    raise ValueError("User no longer exists")
                await require_conversation_access(db, user, meta[0])
            return True
        except Exception:
            self.disconnect(websocket)
            try:
                await websocket.close(code=1008)
            except Exception:
                pass
            return False

    async def broadcast_to_conversation(
        self,
        conversation_id: UUID,
        payload: dict[str, Any],
        exclude_socket: WebSocket | None = None,
    ) -> None:
        """Broadcasts a JSON payload to all connected clients in a conversation."""
        sockets = list(self._conversations.get(conversation_id, set()))
        message_text = json.dumps(payload, default=str)
        for ws in sockets:
            if ws != exclude_socket and await self._authorized_socket(ws):
                try:
                    await ws.send_text(message_text)
                except Exception:
                    self.disconnect(ws)

    async def send_to_user(
        self,
        user_id: UUID,
        payload: dict[str, Any],
    ) -> None:
        """Sends a JSON payload directly to all active connections for a specific user."""
        sockets = list(self._users.get(user_id, set()))
        message_text = json.dumps(payload, default=str)
        for ws in sockets:
            if not await self._authorized_socket(ws):
                continue
            try:
                await ws.send_text(message_text)
            except Exception:
                self.disconnect(ws)


connection_manager = ConnectionManager()
