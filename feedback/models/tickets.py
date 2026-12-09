from uuid import UUID
from sqlalchemy import ForeignKey, String, Text, Boolean
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel


class FeedbackTicket(AbstractBaseModel):
    __tablename__ = 'feedback_ticket'
    reporter_id: Mapped[UUID] = mapped_column(ForeignKey('user.id', ondelete='CASCADE'), index=True)
    organization_key: Mapped[str] = mapped_column(String(64), index=True)
    dashboard: Mapped[str] = mapped_column(String(20))
    category: Mapped[str] = mapped_column(String(30), index=True)
    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text)
    page_path: Mapped[str] = mapped_column(String(500), default='')
    app_version: Mapped[str] = mapped_column(String(100), default='unknown')
    status: Mapped[str] = mapped_column(String(30), default='new', index=True)
    assignee_id: Mapped[UUID | None] = mapped_column(ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    request_digest: Mapped[str] = mapped_column(String(64))


class FeedbackEntry(AbstractBaseModel):
    __tablename__ = 'feedback_entry'
    ticket_id: Mapped[UUID] = mapped_column(ForeignKey('feedback_ticket.id', ondelete='CASCADE'), index=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey('user.id', ondelete='CASCADE'))
    body: Mapped[str] = mapped_column(Text)
    internal: Mapped[bool] = mapped_column(Boolean, default=False)
    kind: Mapped[str] = mapped_column(String(20), default='reply')


class FeedbackScreenshot(AbstractBaseModel):
    __tablename__ = 'feedback_screenshot'
    ticket_id: Mapped[UUID] = mapped_column(ForeignKey('feedback_ticket.id', ondelete='CASCADE'), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(Text)
    bucket: Mapped[str | None] = mapped_column(String(255), nullable=True)
    size_bytes: Mapped[int] = mapped_column()
