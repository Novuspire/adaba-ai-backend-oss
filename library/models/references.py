from datetime import datetime
from uuid import UUID
from sqlalchemy import JSON, DateTime, ForeignKey, String, Integer, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel


class LegalReference(AbstractBaseModel):
    __tablename__ = 'legal_reference'
    upload_id: Mapped[UUID | None] = mapped_column(ForeignKey('library_upload.id', ondelete='SET NULL'), unique=True, nullable=True)
    organization_key: Mapped[str] = mapped_column(String(64), index=True)
    store_id: Mapped[str] = mapped_column(String(100))
    details: Mapped[dict] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    provider_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    provider_file_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    use_for_triage: Mapped[bool] = mapped_column(default=True, server_default=true())
    jurisdiction_override: Mapped[str | None] = mapped_column(String(100))
    review_status: Mapped[str] = mapped_column(String(30), default='draft', server_default='draft', index=True)
    verified_revision: Mapped[int | None] = mapped_column(nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    passages: Mapped[list | None] = mapped_column(JSON, nullable=True)
    approved_revision: Mapped[int | None] = mapped_column(nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    replaces_id: Mapped[UUID | None] = mapped_column(ForeignKey('legal_reference.id', ondelete='SET NULL'), nullable=True)


class LegalReferenceEvent(AbstractBaseModel):
    __tablename__ = 'legal_reference_event'
    reference_id: Mapped[UUID] = mapped_column(ForeignKey('legal_reference.id', ondelete='CASCADE'), index=True)
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    revision: Mapped[int] = mapped_column()
    action: Mapped[str] = mapped_column(String(40))
    details: Mapped[dict] = mapped_column(JSON)


class LegalReviewer(AbstractBaseModel):
    __tablename__ = 'legal_reviewer'
    __table_args__ = (UniqueConstraint('organization_key', 'user_id'),)
    organization_key: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey('user.id', ondelete='CASCADE'))
    granted_by: Mapped[UUID | None] = mapped_column(ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    active: Mapped[bool] = mapped_column(default=True, server_default='true')
