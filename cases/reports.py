"""Text-first draft creation/editing for the survivor report wizard."""
from datetime import date
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from cases.intake import SurvivorIntake, apply_intake
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from cases.consent import latest_consent
from cases.models.cases import Case, CaseStatus, Testimony, CaseEvidence, CaseDocument
from cases.schemas import CaseResponse
from cases.utils import default_case_no, compute_case_hash
from includes.utils.database import get_db
from system.models.audit import AuditAction
from system.services.audit import log_audit_event
from users.dependencies import get_current_user
from users.models.users import User
from users.authorization import has_role

router = APIRouter(prefix="/case-reports", tags=["Survivor report drafts"])

class ReportDraftReceipt(CaseResponse):
    story_version: int
    intake_version: int


class ReportDraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    testimony: str = Field(min_length=1, max_length=30000)
    happened_at: date | None = None
    platforms: list[str] = Field(default_factory=list, max_length=20)
    involved_people: str = Field(default="", max_length=3000)
    is_recurring: Literal["yes", "no", "unsure", ""] = ""
    share_with_lawyer: bool
    recording_ids: list[UUID] = Field(default_factory=list, max_length=50)
    story_confirmed: bool = False
    expected_story_version: int | None = Field(default=None, ge=0)
    intake_context: SurvivorIntake | None = None
    expected_intake_version: int | None = Field(default=None, ge=0)

    @model_validator(mode='after')
    def intake_version_required(self):
        if self.intake_context is not None and self.expected_intake_version is None:
            raise ValueError('Provide the current intake version when saving preferences.')
        return self


async def load_report(db, case_id):
    return await db.scalar(select(Case).where(Case.id == case_id).execution_options(populate_existing=True).with_for_update().options(
        selectinload(Case.testimonies).selectinload(Testimony.media),
        selectinload(Case.evidences).selectinload(CaseEvidence.media),
        selectinload(Case.documents).selectinload(CaseDocument.media)))


@router.put("/{case_id}", response_model=ReportDraftReceipt,
    summary="Create or update a text-first report draft",
    description="After current consent, save the authenticated survivor's story and report context "
        "under a client-generated case UUID. Evidence is optional and may be attached separately. "
        "Repeated PUTs update the same draft; a submitted report cannot be edited here. "
        "Optional survivor intake and safe-contact preferences are saved atomically with an intake-version guard, "
        "outside provider inputs and legal drafts. Saving does not submit the case or start an assessment.")
async def save_report(case_id: UUID, payload: ReportDraftInput,
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    await save_report_record(case_id, payload, db, user)
    await db.commit()
    saved = await load_report(db, case_id)
    from cases.story import story_revisions
    rows = await story_revisions(db, saved.id)
    return ReportDraftReceipt(**CaseResponse.model_validate(saved).model_dump(),
        story_version=rows[0].version if rows else 0, intake_version=saved.intake_version or 0)


async def save_report_record(case_id, payload, db, user):
    if not has_role(user, "survivor"):
        raise HTTPException(status_code=403, detail="Survivor access is required.")
    if not payload.testimony.strip() or any(not value.strip() or len(value) > 255 for value in payload.platforms):
        raise HTTPException(status_code=422, detail="Enter a story and valid platform names.")
    if await latest_consent(db, user.id) is None:
        raise HTTPException(status_code=409, detail="Please accept the current consent before saving a report.")
    case = await load_report(db, case_id)
    creating = case is None
    if case is not None and case.user_id != user.id:
        raise HTTPException(status_code=404, detail="Report was not found.")
    if case is not None and case.status != CaseStatus.DRAFT:
        raise HTTPException(status_code=409, detail="Only draft reports can be edited here.")
    if creating:
        # Client-generated draft UUID provides a stable retry key. Random case
        # numbering avoids a read-max/increment race with another draft.
        case = Case(id=case_id, case_no=default_case_no(), user_id=user.id,
            organization_key=user.organization_key, survivor_alias=user.survivor_alias,
            testimonies=[], evidences=[], documents=[], audit_logs=[])
        db.add(case)
    from cases.story import record_story, story_revisions
    rows = await story_revisions(db, case.id)
    if payload.expected_story_version is not None and payload.expected_story_version != (rows[0].version if rows else 0):
        raise HTTPException(409, "Your draft changed in another window. Reload before saving.")
    if payload.intake_context is not None:
        apply_intake(case, payload.intake_context, payload.expected_intake_version)
    if 'recording_ids' not in payload.model_fields_set and case.testimonies:
        payload.recording_ids = [UUID(value) for value in (case.testimonies[0].additional_context or {}).get('recording_ids', [])]
    from cases.models.transcription import TranscriptionJob
    await db.flush()
    for recording_id in payload.recording_ids:
        jobs=(await db.scalars(select(TranscriptionJob).where(
            TranscriptionJob.recording_id==recording_id,TranscriptionJob.user_id==user.id).with_for_update())).all()
        if not jobs or any(job.case_id and job.case_id!=case.id for job in jobs):
            raise HTTPException(404,'Recording was not found for this report.')
        for job in jobs:
            job.case_id=case.id
    await record_story(db, case, payload.testimony, payload.story_confirmed)
    context = {"reported_date": payload.happened_at.isoformat() if payload.happened_at else None,
        "platforms": payload.platforms, "involved_people": payload.involved_people,
        "is_recurring": payload.is_recurring, "recording_ids": [str(id) for id in payload.recording_ids], "story_confirmed": payload.story_confirmed}
    if case.testimonies:
        testimony = sorted(case.testimonies, key=lambda item: str(item.date_added))[0]
        testimony.text, testimony.additional_context = payload.testimony, context
        testimony.platform = ", ".join(payload.platforms)[:255] or None
    else:
        case.testimonies.append(Testimony(user_id=user.id, media=None, text=payload.testimony, additional_context=context,
            platform=", ".join(payload.platforms)[:255] or None))
    case.lawyer_sharing_allowed = payload.share_with_lawyer
    await db.flush()
    case.case_hash = compute_case_hash(case)
    await log_audit_event(db, action=AuditAction.CREATE if creating else AuditAction.UPDATE,
        resource_type="case", resource_id=case.id, actor_id=user.id, actor_email=user.email,
        description="Survivor report draft saved", details={"lawyer_sharing_allowed": payload.share_with_lawyer,
            "intake_version": case.intake_version or 0})
    return case
