"""Single-use organization invitations; only token digests are persisted."""
from datetime import datetime
from uuid import UUID
from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel, fk_column


class StaffInvitation(AbstractBaseModel):
    __tablename__ = 'staff_invitation'
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    organization_key: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    invited_by_id: Mapped[UUID | None] = fk_column('user.id', nullable=True, ondelete='SET NULL')
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
