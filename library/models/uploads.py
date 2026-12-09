from uuid import UUID
from sqlalchemy import ForeignKey, String, DateTime
from sqlalchemy.orm import Mapped, mapped_column
from datetime import datetime
from includes.models import AbstractBaseModel

class LibraryUpload(AbstractBaseModel):
    __tablename__ = 'library_upload'
    uploader_id: Mapped[UUID] = mapped_column(ForeignKey('user.id', ondelete='CASCADE'), index=True)
    organization_key: Mapped[str] = mapped_column(String(64), index=True)
    filename: Mapped[str] = mapped_column(String(150))
    size_bytes: Mapped[int] = mapped_column()
    sha256: Mapped[str] = mapped_column(String(64))
    bucket: Mapped[str] = mapped_column(String(255))
    region: Mapped[str] = mapped_column(String(40))
    storage_key: Mapped[str] = mapped_column(String(300))
    store_id: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(24), default='awaiting_upload', index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    processing_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    receipt_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
