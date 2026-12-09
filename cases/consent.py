from includes.schemas import TimestampResponse
from typing import Literal
from uuid import UUID
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from cases.models.triage import CaseConsent
from cases.models.cases import Case
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.models.users import User

CONSENT_VERSION = "2026-11-27-v3"
LEGACY_CONSENT_VERSION = "2026-11-15-v2"


class LegacyConsentAcceptance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal["2026-11-15-v2"]
    encryptedStorage: Literal[True]
    aiAndLawyerReview: Literal[True]
    editBeforeSubmission: Literal[True]
    legalSupportSharing: Literal[True]
    aiTimelineProcessing: bool = False
    aiDisclosureVersion: Literal["2026-11-15"]
    recordedTranscription: bool = False


class ConsentAcceptance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal["2026-11-27-v3"]
    caseId: UUID
    encryptedStorage: Literal[True]
    editBeforeSubmission: Literal[True]
    legalSupportSharing: Literal[True]
    aiTimelineProcessing: StrictBool = False
    aiCaseAssessment: StrictBool = False


class TranscriptionOptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    caseId: UUID


class ConsentReceipt(TimestampResponse):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    version: str
    date_added: datetime


class SavedConsentChoices(BaseModel):
    aiTimelineProcessing: bool
    aiCaseAssessment: bool


async def latest_consent(db: AsyncSession, user_id: UUID, case_id: UUID | None = None) -> CaseConsent | None:
    scope = CaseConsent.version == CONSENT_VERSION
    if case_id is not None:
        scope &= CaseConsent.acknowledgements["caseId"].as_string() == str(case_id)
    result = await db.execute(
        select(CaseConsent).where(CaseConsent.user_id == user_id, or_(
            scope, CaseConsent.version == LEGACY_CONSENT_VERSION,
        )).order_by((CaseConsent.version == CONSENT_VERSION).desc(), CaseConsent.date_added.desc(), CaseConsent.id.desc()).limit(1)
    )
    return result.scalar_one_or_none()


def processing_allowed(consent: CaseConsent | None, purpose: str, *, case_id: UUID) -> bool:
    return bool(
        consent and consent.version == CONSENT_VERSION
        and consent.acknowledgements.get("caseId") == str(case_id)
        and consent.acknowledgements.get(purpose) is True
    )


async def assessment_allowed(db: AsyncSession, case: Case) -> bool:
    if case.submission_consent_id is None:
        return False
    consent = await db.get(CaseConsent, case.submission_consent_id)
    return bool(consent and consent.user_id == case.user_id
        and processing_allowed(consent, "aiCaseAssessment", case_id=case.id))


router = APIRouter(prefix="/case-consents", tags=["Case consent"])


@router.get("/{case_id}", response_model=SavedConsentChoices,
    summary="Read my saved AI choices for a report",
    description="Returns the signed-in survivor's current choices for this report, including a saved decision to decline AI.")
async def read_consent_choices(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user)):
    consent = await latest_consent(db, user.id, case_id)
    if not consent or consent.version != CONSENT_VERSION:
        raise HTTPException(404, "No saved consent choices for this report.")
    response.headers["Cache-Control"] = "private, no-store"
    return SavedConsentChoices(
        aiTimelineProcessing=processing_allowed(consent, "aiTimelineProcessing", case_id=case_id),
        aiCaseAssessment=processing_allowed(consent, "aiCaseAssessment", case_id=case_id),
    )


@router.post("", response_model=ConsentReceipt, status_code=201,
    summary="Accept current report consent",
    description="Records the signed-in survivor's acknowledgements for the current consent version. "
        "The server supplies the actor and acceptance time. Current consent is required before "
        "saving or submitting a report; this endpoint does not create a case.")
async def accept_consent(
    payload: ConsentAcceptance | LegacyConsentAcceptance,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Serialize receipt changes so recording opt-in cannot overwrite newer choices.
    await db.scalar(select(User.id).where(User.id == current_user.id).with_for_update())
    # Actor and acceptance time are server-owned, never supplied by the client.
    receipt = CaseConsent(
        user_id=current_user.id, version=payload.version,
        acknowledgements=payload.model_dump(mode="json", exclude={"version"}),
    )
    db.add(receipt)
    await db.commit()
    await db.refresh(receipt)
    return receipt


@router.post("/transcription", response_model=ConsentReceipt, status_code=201,
    summary="Opt in to third-party transcription for a report")
async def opt_in_to_transcription(
    payload: TranscriptionOptIn,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    consent = await latest_consent(db, user.id, payload.caseId)
    if not consent or consent.version != CONSENT_VERSION:
        raise HTTPException(409, "Review the current report consent before recording.")
    if consent.acknowledgements.get("recordedTranscription") is True:
        return consent
    receipt = CaseConsent(user_id=user.id, version=CONSENT_VERSION,
        acknowledgements={**consent.acknowledgements, "recordedTranscription": True})
    db.add(receipt)
    await db.commit()
    await db.refresh(receipt)
    return receipt
