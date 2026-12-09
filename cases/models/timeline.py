"""Append-only survivor chronology corrections, separate from internal AI assessments."""
from uuid import UUID
from sqlalchemy import JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel, fk_column

class TimelineRevision(AbstractBaseModel):
    __tablename__ = "case_timeline_revision"
    __table_args__ = (UniqueConstraint("case_id", "version"),)
    case_id: Mapped[UUID] = fk_column("case.id", ondelete="CASCADE")
    version: Mapped[int] = mapped_column(nullable=False)
    author_id: Mapped[UUID | None] = fk_column("user.id", nullable=True, ondelete="SET NULL")
    assessment_id: Mapped[UUID | None] = fk_column("case_assessment.id", nullable=True, ondelete="SET NULL")
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    events: Mapped[list] = mapped_column(JSON, nullable=False)

    editor_state: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}", nullable=False)
