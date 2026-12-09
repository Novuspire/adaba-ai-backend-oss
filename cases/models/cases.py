from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Optional
from uuid import UUID

from sqlalchemy import DateTime, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from constants.models import TableNames
from cases.utils import default_case_no
from includes.models import AbstractBaseModel, fk_column
from includes.models.media import HasMediaMixin

if TYPE_CHECKING:
    from users.models.users import User


class CaseDocumentType(StrEnum):
    AFFIDAVIT = "affidavit"
    EVIDENCE_INDEX = "evidence_index"
    COURT_FILING = "court_filing"
    COURT_NOTICE = "court_notice"


class CaseDocumentStatus(StrEnum):
    AVAILABLE = "available"
    FILED = "filed"
    RECEIVED = "received"
    SUPERSEDED = "superseded"


class CaseEvidenceVariant(StrEnum):
    LINK = "link"
    IMAGE = "image"
    DOCUMENT = "document"
    AUDIO = "audio"
    VIDEO = "video"


class CaseEvidenceStatus(StrEnum):
    UNDER_REVIEW = "under_review"
    NEEDS_CONTEXT = "needs_context"
    ACCEPTED = "accepted"


class CaseStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    UNDER_REVIEW = "under_review"
    LAWYER_ASSIGNED = "lawyer_assigned"
    EVIDENCE_VERIFIED = "evidence_verified"
    COURT_READY = "court_ready"
    CLOSED = "closed"


class Case(AbstractBaseModel):
    __tablename__ = TableNames.CASE

    case_no: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        index=True,
        default=default_case_no,
        nullable=False,
    )
    status: Mapped[CaseStatus] = mapped_column(
        String(20), default=CaseStatus.DRAFT, nullable=False
    )
    action_needed: Mapped[bool] = mapped_column(default=False, nullable=False)
    case_hash: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, index=True
    )
    audit_logs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, server_default="[]", default=list, nullable=False
    )

    last_checkin_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    survivor_alias: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    issue_type: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    priority: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)

    lawyer_sharing_allowed: Mapped[bool] = mapped_column(default=False, server_default="false", nullable=False)
    organization_key: Mapped[str] = mapped_column(String(64), default="default", server_default="default", nullable=False)
    assigned_lawyer_id: Mapped[Optional[UUID]] = fk_column(f"{TableNames.USER}.id", nullable=True, ondelete="SET NULL")
    legal_name_approval: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    assignment_revision: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    assessment_context: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}", nullable=False)
    survivor_intake: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}", nullable=False)
    intake_version: Mapped[int] = mapped_column(default=0, server_default="0", nullable=False)

    submission_consent_id: Mapped[Optional[UUID]] = fk_column(
        "case_consent.id", nullable=True, ondelete="RESTRICT"
    )

    user_id: Mapped[Optional[UUID]] = fk_column(
        f"{TableNames.USER}.id", nullable=True, ondelete="SET NULL"
    )
    user: Mapped[Optional["User"]] = relationship(back_populates="cases", foreign_keys=[user_id])

    testimonies: Mapped[list["Testimony"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )
    evidences: Mapped[list["CaseEvidence"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )
    documents: Mapped[list["CaseDocument"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )


class CaseDocument(AbstractBaseModel, HasMediaMixin):
    __tablename__ = TableNames.CASE_DOCUMENT

    title: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    type: Mapped[CaseDocumentType] = mapped_column(
        String(30), default=CaseDocumentType.AFFIDAVIT, nullable=False
    )
    status: Mapped[CaseDocumentStatus] = mapped_column(
        String(30), default=CaseDocumentStatus.AVAILABLE, nullable=False
    )

    case_id: Mapped[UUID] = fk_column(
        f"{TableNames.CASE}.id", nullable=False, ondelete="CASCADE"
    )
    case: Mapped[Case] = relationship(back_populates="documents")


class Testimony(AbstractBaseModel, HasMediaMixin):
    __tablename__ = TableNames.TESTIMONY

    text: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    date: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    platform: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    additional_context: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSON, default=dict, server_default="{}", nullable=True
    )

    user_id: Mapped[Optional[UUID]] = fk_column(
        f"{TableNames.USER}.id", nullable=True, ondelete="SET NULL"
    )
    user: Mapped[Optional["User"]] = relationship(back_populates="testimonies")

    case_id: Mapped[Optional[UUID]] = fk_column(
        f"{TableNames.CASE}.id", nullable=True, ondelete="CASCADE"
    )
    case: Mapped[Optional[Case]] = relationship(back_populates="testimonies")


class CaseEvidence(AbstractBaseModel, HasMediaMixin):
    __tablename__ = TableNames.CASE_EVIDENCE

    upload_request_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    context: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    variant: Mapped[CaseEvidenceVariant] = mapped_column(
        String(20), default=CaseEvidenceVariant.IMAGE, nullable=False
    )
    link: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    status: Mapped[CaseEvidenceStatus] = mapped_column(
        String(20), default=CaseEvidenceStatus.UNDER_REVIEW, nullable=False
    )
    case_id: Mapped[UUID] = fk_column(
        f"{TableNames.CASE}.id", nullable=False, ondelete="CASCADE"
    )
    case: Mapped[Case] = relationship(back_populates="evidences")
