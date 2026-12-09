"""Transactional email outbox. Contains references only, never testimony or evidence."""
from uuid import UUID
from datetime import datetime
from sqlalchemy import String, ForeignKey, DateTime
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel

class EmailDelivery(AbstractBaseModel):
    __tablename__ = 'email_delivery'
    event_key: Mapped[str] = mapped_column(String(255), unique=True)
    recipient_id: Mapped[UUID] = mapped_column(ForeignKey('user.id', ondelete='CASCADE'))
    case_id: Mapped[UUID | None] = mapped_column(ForeignKey('case.id', ondelete='CASCADE'), nullable=True)
    ticket_id: Mapped[UUID | None] = mapped_column(ForeignKey('feedback_ticket.id', ondelete='CASCADE'), nullable=True)
    kind: Mapped[str] = mapped_column(String(32))
    assignment_revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    message_id: Mapped[UUID | None] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(String(24), default='queued', index=True)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    provider_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
