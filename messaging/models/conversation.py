from datetime import datetime
from typing import TYPE_CHECKING, Optional
from uuid import UUID

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from constants.models import TableNames
from includes.models import AbstractBaseModel, fk_column

if TYPE_CHECKING:
    from cases.models.cases import Case
    from messaging.models.message import Message
    from users.models.users import User


class Conversation(AbstractBaseModel):
    """Represents a chat thread between users, optionally tied to a legal case."""

    __tablename__ = TableNames.CONVERSATION

    case_thread_key: Mapped[Optional[str]] = mapped_column(String(160), nullable=True, unique=True)

    title: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
        comment="Optional human-friendly subject or conversation title",
    )

    case_id: Mapped[Optional[UUID]] = fk_column(
        f"{TableNames.CASE}.id",
        nullable=True,
        ondelete="SET NULL",
        comment="Optional foreign key link to an associated legal case",
    )
    case: Mapped[Optional["Case"]] = relationship(
        foreign_keys=[case_id],
        lazy="selectin",
    )

    created_by_id: Mapped[Optional[UUID]] = fk_column(
        f"{TableNames.USER}.id",
        nullable=True,
        ondelete="SET NULL",
        comment="User who initiated the conversation",
    )
    created_by: Mapped[Optional["User"]] = relationship(
        foreign_keys=[created_by_id],
        lazy="selectin",
    )

    participants: Mapped[list["ConversationParticipant"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="Message.date_added.asc()",
        lazy="selectin",
    )


class ConversationParticipant(AbstractBaseModel):
    """Associates users with conversations, tracking participant presence and read state."""

    __tablename__ = TableNames.CONVERSATION_PARTICIPANT

    conversation_id: Mapped[UUID] = fk_column(
        f"{TableNames.CONVERSATION}.id",
        nullable=False,
        ondelete="CASCADE",
    )
    conversation: Mapped["Conversation"] = relationship(
        back_populates="participants",
    )

    user_id: Mapped[UUID] = fk_column(
        f"{TableNames.USER}.id",
        nullable=False,
        ondelete="CASCADE",
    )
    user: Mapped["User"] = relationship(
        lazy="selectin",
    )

    last_read_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="Timestamp when this participant last viewed the conversation",
    )
