from datetime import datetime
from uuid import UUID
from sqlalchemy import DateTime, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel, fk_column


class TriageJob(AbstractBaseModel):
    __tablename__ = "triage_job"
    __table_args__ = (UniqueConstraint("case_id", "snapshot_digest"),)
    case_id: Mapped[UUID] = fk_column("case.id")
    snapshot_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(default=0, nullable=False)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    available_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    assessment_id: Mapped[UUID | None] = fk_column("case_assessment.id", nullable=True, ondelete="SET NULL")
