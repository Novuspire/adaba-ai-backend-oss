from datetime import datetime
from typing import Any, Optional
from uuid import UUID


from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

from cases.schemas import AssetResponse
from users.models.users import User
from users.identity import survivor_display_name


class UserSummaryResponse(BaseModel):
    """Minimal user profile summary for message senders, receivers, and participants."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    display_name: str
    email: str | None = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def protect_survivor_identity(cls, value: Any, info: ValidationInfo):
        if not isinstance(value, User):
            return value
        case = (info.context or {}).get("case")
        if value.role == "survivor" or (case is not None and value.id == case.user_id):
            return {"id": value.id, "display_name": survivor_display_name(case if case is not None and case.user_id == value.id else None, value.survivor_alias)}
        name = " ".join(filter(None, [value.first_name, value.last_name]))
        return {"id": value.id, "display_name": name or value.email, "email": value.email,
                "first_name": value.first_name, "last_name": value.last_name}


class MessageAttachmentResponse(BaseModel):
    """Schema representing an attachment on a message."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: Optional[str] = None
    mime_type: Optional[str] = None
    file_size: Optional[int] = None
    media_id: Optional[UUID] = None
    media: Optional[AssetResponse] = None
    date_added: datetime


class MessageResponse(BaseModel):
    """Schema representing a chat message."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conversation_id: UUID
    sender_id: UUID
    sender: Optional[UserSummaryResponse] = None
    receiver_id: Optional[UUID] = None
    receiver: Optional[UserSummaryResponse] = None
    content: Optional[str] = None
    is_read: bool = False
    read_at: Optional[datetime] = None
    attachments: list[MessageAttachmentResponse] = Field(default_factory=list)
    date_added: datetime


class ConversationParticipantResponse(BaseModel):
    """Schema representing a conversation participant."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    user: Optional[UserSummaryResponse] = None
    last_read_at: Optional[datetime] = None
    date_added: datetime


class ConversationResponse(BaseModel):
    """Schema representing a conversation thread."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: Optional[str] = None
    case_id: Optional[UUID] = None
    created_by_id: Optional[UUID] = None
    created_by: Optional[UserSummaryResponse] = None
    participants: list[ConversationParticipantResponse] = Field(default_factory=list)
    last_message: Optional[MessageResponse] = None
    unread_count: int = 0
    date_added: datetime
    last_updated: datetime


class ConversationCreate(BaseModel):
    """Payload to create a new conversation thread."""

    title: Optional[str] = Field(None, max_length=255, description="Optional conversation title")
    case_id: Optional[UUID] = Field(None, description="Optional associated case ID")
    participant_ids: list[UUID] = Field(
        default_factory=list,
        description="List of user IDs to include as conversation participants",
    )


class MessageCreate(BaseModel):
    """Payload to send a new text message."""

    content: Optional[str] = Field(None, description="Message text content")
    receiver_id: Optional[UUID] = Field(None, description="Optional direct recipient user ID")


class MarkMessagesReadResponse(BaseModel):
    """Response returned when marking messages as read."""

    conversation_id: UUID
    marked_count: int
    read_at: datetime


class WebSocketEventExample(BaseModel):
    """Example structure of a WebSocket event."""

    event: str
    description: str
    direction: str = Field(description="'client_to_server' or 'server_to_client'")
    payload_example: dict[str, Any]


class WebSocketProtocolDocsResponse(BaseModel):
    """Documentation schema for the real-time WebSocket messaging protocol."""

    endpoint: str = "/ws/conversations/{conversation_id}?token=<jwt_access_token>"
    description: str
    authentication: dict[str, str]
    client_events: list[WebSocketEventExample]
    server_events: list[WebSocketEventExample]
