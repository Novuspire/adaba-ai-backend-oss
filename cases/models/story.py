"""Immutable story snapshots. Unconfirmed revisions are owner-private."""
from uuid import UUID
from datetime import datetime
from sqlalchemy import Boolean, String, Text, UniqueConstraint, DateTime
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel, fk_column

class StoryRevision(AbstractBaseModel):
    __tablename__ = 'case_story_revision'
    __table_args__ = (UniqueConstraint('case_id', 'version'),)
    case_id: Mapped[UUID] = fk_column('case.id', ondelete='CASCADE')
    author_id: Mapped[UUID | None] = fk_column('user.id', nullable=True, ondelete='SET NULL')
    version: Mapped[int] = mapped_column(nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False)

    recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recorded_timezone: Mapped[str | None] = mapped_column(String(80), nullable=True)
