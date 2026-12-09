from uuid import UUID
from datetime import datetime
from sqlalchemy import String, UniqueConstraint, DateTime, JSON, Text
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel, fk_column

class TranscriptionJob(AbstractBaseModel):
    __tablename__ = 'transcription_job'
    __table_args__ = (UniqueConstraint('user_id', 'recording_id', 'chunk_index'),)
    sha256: Mapped[str] = mapped_column(String(64))
    recording_id: Mapped[UUID] = mapped_column()
    chunk_index: Mapped[int] = mapped_column()
    storage_key: Mapped[str] = mapped_column(String(300))
    bucket: Mapped[str] = mapped_column(String(255))
    user_id: Mapped[UUID] = fk_column('user.id', ondelete='CASCADE')
    consent_id: Mapped[UUID] = fk_column('case_consent.id')
    case_id: Mapped[UUID | None] = fk_column('case.id', nullable=True, ondelete='CASCADE')
    upload_id: Mapped[str] = mapped_column(String(255))
    provider_job_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default='uploaded')
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    attempts: Mapped[int] = mapped_column(default=0, server_default='0')
    available_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(40), nullable=True)


class RecordingSession(AbstractBaseModel):
    __tablename__ = 'recording_session'
    user_id: Mapped[UUID] = fk_column('user.id', ondelete='CASCADE')
    consent_id: Mapped[UUID] = fk_column('case_consent.id')
    case_id: Mapped[UUID | None] = fk_column('case.id', nullable=True, ondelete='CASCADE')
    time_zone: Mapped[str] = mapped_column(String(80), default='UTC', server_default='UTC')
    section_count: Mapped[int | None] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(String(20), default='uploading')
    transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
