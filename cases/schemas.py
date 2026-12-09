from includes.schemas import TimestampResponse
from datetime import datetime
from typing import Any, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field

from cases.models.cases import (
    CaseDocumentStatus,
    CaseDocumentType,
    CaseEvidenceStatus,
    CaseEvidenceVariant,
    CaseStatus,
)


class AssetResponse(TimestampResponse):
    """Schema representing an uploaded media asset."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    original_filename: str
    mime_type: str
    size_bytes: Optional[int] = None
    url: Optional[str] = None
    is_public: bool = False
    date_added: datetime


class CaseEvidenceResponse(TimestampResponse):
    """Schema representing evidence attached directly to a case."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    case_id: UUID
    context: Optional[str] = None
    variant: CaseEvidenceVariant
    link: Optional[str] = None
    status: CaseEvidenceStatus
    media_id: Optional[UUID] = None
    media: Optional[AssetResponse] = None
    date_added: datetime


class TestimonyResponse(TimestampResponse):
    """Schema representing a case testimony."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    text: Optional[str] = None
    date: Optional[datetime] = None
    platform: Optional[str] = None
    additional_context: Optional[dict[str, Any]] = None
    media_id: Optional[UUID] = None
    media: Optional[AssetResponse] = None
    date_added: datetime


class CaseDocumentResponse(TimestampResponse):
    """Schema representing an official case document."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: Optional[str] = None
    type: CaseDocumentType
    status: CaseDocumentStatus
    media_id: Optional[UUID] = None
    media: Optional[AssetResponse] = None
    date_added: datetime


class CaseResponse(TimestampResponse):
    """Schema representing a complete case with its testimonies, evidences, and documents."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    case_no: str
    submitted_at: Optional[datetime] = None
    status: CaseStatus
    transcription_status: Optional[str] = None
    action_needed: bool = False
    lawyer_sharing_allowed: bool = False
    case_hash: Optional[str] = None
    audit_logs: list[dict[str, Any]] = Field(default_factory=list)
    user_id: Optional[UUID] = None
    testimonies: list[TestimonyResponse] = Field(default_factory=list)
    evidences: list[CaseEvidenceResponse] = Field(default_factory=list)
    documents: list[CaseDocumentResponse] = Field(default_factory=list)
    date_added: datetime
    last_updated: datetime


class EvidenceDeleteResponse(BaseModel):
    """Schema representing evidence deletion confirmation."""

    message: str
    evidence_id: UUID
    case_id: UUID


class TestimonyDeleteResponse(BaseModel):
    """Schema representing testimony deletion confirmation."""

    message: str
    testimony_id: UUID
    case_id: UUID


class CaseDeleteInitiateResponse(BaseModel):
    """Schema returned after initiating case deletion."""

    message: str
    case_id: UUID
    case_no: str
    expires_in_minutes: int
    target_email: str


class CaseDeleteConfirmRequest(BaseModel):
    """Schema for confirming case deletion with OTP."""

    otp: str = Field(..., min_length=4, max_length=10, description="Verification OTP code")


class CaseDeleteConfirmResponse(BaseModel):
    """Schema returned after successful case deletion confirmation."""

    message: str
    case_id: UUID
    case_no: str
