from datetime import datetime
from typing import TYPE_CHECKING, Optional
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from constants.models import TableNames
from includes.models import AbstractBaseModel, fk_column
from includes.models.media import HasMediaMixin

if TYPE_CHECKING:
    from messaging.models.conversation import Conversation
    from users.models.users import User


class Message(AbstractBaseModel):
    """Represents a text or attachment message in a conversation thread."""

    __tablename__ = TableNames.MESSAGE

    conversation_id: Mapped[UUID] = fk_column(
        f"{TableNames.CONVERSATION}.id",
        nullable=False,
        ondelete="CASCADE",
    )
    conversation: Mapped["Conversation"] = relationship(
        back_populates="messages",
    )

    sender_id: Mapped[UUID] = fk_column(
        f"{TableNames.USER}.id",
        nullable=False,
        ondelete="CASCADE",
        comment="User sending the message",
    )
    sender: Mapped["User"] = relationship(
        foreign_keys=[sender_id],
        lazy="selectin",
    )

    receiver_id: Mapped[Optional[UUID]] = fk_column(
        f"{TableNames.USER}.id",
        nullable=True,
        ondelete="SET NULL",
        comment="Target recipient user (for direct/1-on-1 messages)",
    )
    receiver: Mapped[Optional["User"]] = relationship(
        foreign_keys=[receiver_id],
        lazy="selectin",
    )

    client_request_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, unique=True)

    content: Mapped[Optional[str]] = mapped_column(
        Text(),
        nullable=True,
        comment="Message body text content",
    )

    is_read: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
        index=True,
        comment="Whether the recipient has seen/read the message",
    )
    read_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="Timestamp when message was marked as read",
    )

    attachments: Mapped[list["MessageAttachment"]] = relationship(
        back_populates="message",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class MessageAttachment(AbstractBaseModel, HasMediaMixin):
    """File attachment linked to a message."""

    __tablename__ = TableNames.MESSAGE_ATTACHMENT

    message_id: Mapped[UUID] = fk_column(
        f"{TableNames.MESSAGE}.id",
        nullable=False,
        ondelete="CASCADE",
    )
    message: Mapped["Message"] = relationship(
        back_populates="attachments",
    )

    filename: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
    )
    mime_type: Mapped[Optional[str]] = mapped_column(
        String(100),
        nullable=True,
    )
    file_size: Mapped[Optional[int]] = mapped_column(
        Integer,
        nullable=True,
    )
