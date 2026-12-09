import json
from uuid import UUID

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from includes.utils.database import get_db
from includes.utils.security import decode_access_token
from messaging.schemas import UserSummaryResponse
from messaging.access import require_conversation_access
from fastapi import HTTPException
from messaging.models.conversation import Conversation, ConversationParticipant
from messaging.models.message import Message
from messaging.schemas import (
    MessageResponse,
    WebSocketEventExample,
    WebSocketProtocolDocsResponse,
)
from messaging.services.connection_manager import connection_manager
from users.models.users import User

router = APIRouter(tags=["Messaging - Real-Time WebSocket"])


@router.get(
    "/ws/conversations/protocol",
    response_model=WebSocketProtocolDocsResponse,
    summary="WebSocket protocol & event documentation",
    description=(
        "Describes the real-time WebSocket protocol for chat conversations, "
        "including connection URL, authentication, client-to-server payloads, "
        "and server-to-client broadcast events."
    ),
)
async def get_websocket_protocol_docs() -> WebSocketProtocolDocsResponse:
    """Returns protocol specifications, JSON schemas, and examples for WebSocket consumers."""
    return WebSocketProtocolDocsResponse(
        endpoint="/ws/conversations/{conversation_id}?token=<jwt_access_token>",
        description=(
            "Connect to this endpoint using a WebSocket client (e.g. browser WebSocket, Postman, or mobile client). "
            "Pass your JWT access token via the 'token' query parameter."
        ),
        authentication={
            "type": "JWT Bearer Token",
            "query_param": "token",
            "example": "ws://localhost:8000/ws/conversations/3fa85f64-5717-4562-b3fc-2c963f66afa6?token=eyJhbGciOi...",
        },
        client_events=[
            WebSocketEventExample(
                event="send_message",
                direction="client_to_server",
                description="Send a text message in real-time over the active WebSocket connection.",
                payload_example={"event": "send_message", "content": "Hello everyone!"},
            ),
            WebSocketEventExample(
                event="typing",
                direction="client_to_server",
                description="Broadcast typing indicator status to other conversation participants.",
                payload_example={"event": "typing", "is_typing": True},
            ),
            WebSocketEventExample(
                event="ping",
                direction="client_to_server",
                description="Heartbeat ping to keep the WebSocket connection alive.",
                payload_example={"event": "ping"},
            ),
        ],
        server_events=[
            WebSocketEventExample(
                event="new_message",
                direction="server_to_client",
                description="Dispatched to all connected conversation participants when a new message or attachment is sent.",
                payload_example={
                    "event": "new_message",
                    "data": {
                        "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                        "conversation_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
                        "sender_id": "8e3b2e55-3221-4f1b-83ee-4f3b23c21a44",
                        "sender": {"id": "8e3b2e55-3221-4f1b-83ee-4f3b23c21a44", "email": "alice@example.com"},
                        "content": "Hello everyone!",
                        "attachments": [],
                        "date_added": "2026-09-12T11:45:00Z",
                    },
                },
            ),
            WebSocketEventExample(
                event="user_presence",
                direction="server_to_client",
                description="Dispatched when a user connects (online) or disconnects (offline) from the conversation thread.",
                payload_example={
                    "event": "user_presence",
                    "data": {
                        "user_id": "8e3b2e55-3221-4f1b-83ee-4f3b23c21a44",
                        "user_email": None,
                        "user_name": "Survivor EXAMPLE-001",
                        "status": "online",
                    },
                },
            ),
            WebSocketEventExample(
                event="user_typing",
                direction="server_to_client",
                description="Dispatched when a participant starts or stops typing.",
                payload_example={
                    "event": "user_typing",
                    "data": {
                        "user_id": "8e3b2e55-3221-4f1b-83ee-4f3b23c21a44",
                        "user_name": "Alice Smith",
                        "is_typing": True,
                    },
                },
            ),
            WebSocketEventExample(
                event="messages_read",
                direction="server_to_client",
                description="Dispatched when a participant marks incoming messages as read.",
                payload_example={
                    "event": "messages_read",
                    "data": {
                        "conversation_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
                        "reader_id": "8e3b2e55-3221-4f1b-83ee-4f3b23c21a44",
                        "read_at": "2026-09-12T11:46:00Z",
                        "marked_count": 3,
                    },
                },
            ),
            WebSocketEventExample(
                event="pong",
                direction="server_to_client",
                description="Heartbeat pong reply from the server.",
                payload_example={"event": "pong"},
            ),
        ],
    )



async def get_ws_user(
    token: str | None,
    db: AsyncSession,
) -> User | None:
    """Authenticates a WebSocket connection using a JWT token query parameter."""
    if not token:
        return None

    payload = decode_access_token(token)
    if not payload:
        return None

    user_id_str = payload.get("sub")
    if not user_id_str:
        return None

    try:
        user_id = UUID(user_id_str)
    except ValueError:
        return None

    res = await db.execute(select(User).where(User.id == user_id))
    return res.scalar_one_or_none()


@router.websocket("/ws/conversations/{conversation_id}")
async def conversation_websocket(
    websocket: WebSocket,
    conversation_id: UUID,
    token: str | None = Query(None, description="JWT access token for authentication"),
    db: AsyncSession = Depends(get_db),
) -> None:
    """WebSocket endpoint for real-time conversation messaging, typing indicators, and read receipts."""
    user = await get_ws_user(token, db)
    if user is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    # Verify user has access to conversation
    conv_query = (
        select(Conversation.id)
        .outerjoin(
            ConversationParticipant,
            Conversation.id == ConversationParticipant.conversation_id,
        )
        .where(
            Conversation.id == conversation_id,
            or_(
                ConversationParticipant.user_id == user.id,
                Conversation.created_by_id == user.id,
            ),
        )
    )
    conv_res = await db.execute(conv_query)
    if conv_res.unique().scalar_one_or_none() is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    try:
        conversation = await require_conversation_access(db, user, conversation_id)
    except HTTPException:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    context = {"case": conversation.case}
    identity = UserSummaryResponse.model_validate(user, context=context)
    await connection_manager.connect(websocket, conversation_id, user.id)

    # Announce user online in conversation
    await connection_manager.broadcast_to_conversation(
        conversation_id,
        {
            "event": "user_presence",
            "data": {
                "user_id": str(user.id),
                "user_email": identity.email,
                "user_name": identity.display_name,
                "status": "online",
            },
        },
        exclude_socket=websocket,
    )

    try:
        while True:
            raw_data = await websocket.receive_text()
            try:
                msg_payload = json.loads(raw_data)
            except json.JSONDecodeError:
                continue

            event_type = msg_payload.get("event")

            # Handle typing indicator
            if event_type == "typing":
                is_typing = bool(msg_payload.get("is_typing", True))
                await connection_manager.broadcast_to_conversation(
                    conversation_id,
                    {
                        "event": "user_typing",
                        "data": {
                            "user_id": str(user.id),
                            "user_name": identity.display_name,
                            "is_typing": is_typing,
                        },
                    },
                    exclude_socket=websocket,
                )

            # Handle real-time text message sent via WebSocket
            elif event_type == "send_message":
                text_content = msg_payload.get("content")
                if text_content and text_content.strip():
                    new_msg = Message(
                        conversation_id=conversation_id,
                        sender_id=user.id,
                        content=text_content.strip(),
                        is_read=False,
                    )
                    db.add(new_msg)
                    await db.commit()

                    reloaded_res = await db.execute(
                        select(Message)
                        .where(Message.id == new_msg.id)
                        .options(
                            selectinload(Message.sender),
                            selectinload(Message.receiver),
                            selectinload(Message.attachments),
                        )
                    )
                    saved = reloaded_res.scalar_one()
                    resp_dict = MessageResponse.model_validate(saved, context=context).model_dump(mode="json")

                    await connection_manager.broadcast_to_conversation(
                        conversation_id,
                        {
                            "event": "new_message",
                            "data": resp_dict,
                        },
                    )

            # Ping/pong heartbeat
            elif event_type == "ping":
                await websocket.send_text(json.dumps({"event": "pong"}))

    except WebSocketDisconnect:
        connection_manager.disconnect(websocket)
        await connection_manager.broadcast_to_conversation(
            conversation_id,
            {
                "event": "user_presence",
                "data": {
                    "user_id": str(user.id),
                    "user_email": identity.email,
                    "user_name": identity.display_name,
                    "status": "offline",
                },
            },
        )
