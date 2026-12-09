import asyncio
from datetime import datetime
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from cases.access import reviewer_can_access
from cases.assessment import AssessmentContext
from cases.models.cases import Case, CaseStatus, Testimony, CaseEvidence, CaseDocument
from cases.models.triage import CaseAssessment, CaseConsent
from cases.schemas import CaseResponse
from configs.triage import get_triage_settings
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.models.users import User
from users.models.lawyer_profile import LawyerProfile, profile_verified
from users.authorization import has_role, is_developer
from triage.models import TriageJob
from triage.queue import enqueue_submission, utcnow
from cases.consent import assessment_allowed
from triage.wake import wake_worker
from system.models.audit import AuditAction
from system.services.audit import log_audit_event

router = APIRouter(prefix="/review/cases", tags=["Case review"])


class IncomingReportSummary(BaseModel):
    id: UUID
    case_no: str
    status: CaseStatus
    created_at: datetime = Field(description="Case creation time; a draft may precede submission.")
    last_updated: datetime
    consent_recorded: bool = Field(description="Whether a submission consent receipt is linked to this case.")
    lawyer_sharing_allowed: bool = Field(description="The survivor's saved choice about sharing with a lawyer.")
    testimony_count: int
    evidence_count: int


class IncomingReportPage(BaseModel):
    items: list[IncomingReportSummary]
    total: int = Field(description="Matching incoming reports before limit and offset are applied.")
    limit: int
    offset: int


class SubmissionConsentSummary(BaseModel):
    id: UUID
    version: str
    accepted_at: datetime
    acknowledgements: dict


class IncomingReportDetail(BaseModel):
    case: CaseResponse
    submission_consent: SubmissionConsentSummary | None = Field(
        description="Receipt linked when the survivor submitted the report; may be absent on historical cases.")


async def review_case(db, user, case_id, *, organizer=False):
    case = await db.scalar(select(Case).where(Case.id == case_id).with_for_update().options(
        selectinload(Case.testimonies).selectinload(Testimony.media),
        selectinload(Case.evidences).selectinload(CaseEvidence.media),
        selectinload(Case.documents).selectinload(CaseDocument.media)))
    if case is None or not reviewer_can_access(user, case) or (organizer and not has_role(user, "organisation")):
        raise HTTPException(status_code=404, detail="Case was not found.")
    return case


@router.get("", summary="List cases available for staff review",
    description="Organization staff see non-draft cases in their organization; lawyers see only "
        "their assigned cases. The response is a compact list limited to 100 cases. "
        "Use `/review/cases/incoming` for the paginated, unassigned intake queue.")
async def review_queue(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    if not (has_role(user, "organisation") or has_role(user, "lawyer")):
        raise HTTPException(status_code=403, detail="Case review access is required.")
    query = select(Case).where(Case.organization_key == user.organization_key, Case.status != CaseStatus.DRAFT)
    if user.role == "lawyer" and not is_developer(user):
        query = query.where(Case.assigned_lawyer_id == user.id, Case.lawyer_sharing_allowed.is_(True))
    cases = (await db.scalars(query.order_by(Case.date_added.desc()).limit(100))).all()
    return [{"id": case.id, "case_no": case.case_no, "status": case.status,
        "assigned_lawyer_id": case.assigned_lawyer_id} for case in cases]


@router.get("/incoming", response_model=IncomingReportPage,
    summary="List incoming, unassigned reports",
    description="For organization staff only. Returns submitted or under-review cases with no "
        "assigned lawyer, scoped to the caller's organization. The list contains case number, "
        "status, case creation/update times, consent/sharing flags and testimony/evidence counts; "
        "it deliberately omits the story and evidence links. `created_at` is when the case was "
        "first saved, not necessarily when a draft was submitted. `total` is the count before pagination.")
async def incoming_reports(
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not has_role(user, "organisation"):
        raise HTTPException(status_code=403, detail="Organization review access is required.")
    filters = (
        Case.organization_key == user.organization_key,
        Case.assigned_lawyer_id.is_(None),
        Case.status.in_((CaseStatus.SUBMITTED, CaseStatus.UNDER_REVIEW)),
    )
    total = await db.scalar(select(func.count(Case.id)).where(*filters)) or 0
    cases = (await db.scalars(
        select(Case).where(*filters).options(
            selectinload(Case.testimonies), selectinload(Case.evidences)
        ).order_by(Case.date_added.desc(), Case.id.desc()).limit(limit).offset(offset)
    )).all()
    return IncomingReportPage(
        items=[IncomingReportSummary(
            id=case.id, case_no=case.case_no, status=case.status,
            created_at=case.date_added, last_updated=case.last_updated,
            consent_recorded=case.submission_consent_id is not None,
            lawyer_sharing_allowed=case.lawyer_sharing_allowed,
            testimony_count=len(case.testimonies), evidence_count=len(case.evidences),
        ) for case in cases],
        total=total, limit=limit, offset=offset,
    )


@router.get("/{case_id}/intake", response_model=IncomingReportDetail,
    summary="Read an organization's submitted report and consent",
    description="For organization staff in the same organization. Returns the saved case story, "
        "evidence metadata and documents plus the submission consent receipt, if present. "
        "Drafts are hidden. The detail remains available after lawyer assignment. This response "
        "contains sensitive survivor information; do not use it with fictional demo libraries.")
async def incoming_report_detail(
    case_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not has_role(user, "organisation"):
        raise HTTPException(status_code=404, detail="Case was not found.")
    case = await db.scalar(select(Case).where(Case.id == case_id).options(
        selectinload(Case.testimonies).selectinload(Testimony.media),
        selectinload(Case.evidences).selectinload(CaseEvidence.media),
        selectinload(Case.documents).selectinload(CaseDocument.media),
    ))
    if case is None or case.status == CaseStatus.DRAFT or case.organization_key != user.organization_key:
        raise HTTPException(status_code=404, detail="Case was not found.")
    consent = await db.get(CaseConsent, case.submission_consent_id) if case.submission_consent_id else None
    if consent is not None and consent.user_id != case.user_id:
        raise HTTPException(status_code=409, detail="Submission consent does not match the report owner.")
    return IncomingReportDetail(
        case=CaseResponse.model_validate(case),
        submission_consent=SubmissionConsentSummary(
            id=consent.id, version=consent.version, accepted_at=consent.date_added,
            acknowledgements=consent.acknowledgements,
        ) if consent else None,
    )


@router.get("/{case_id}", response_model=CaseResponse,
    summary="Read a case for authorized staff",
    description="Organization staff may read cases in their organization. Lawyers may read only "
        "assigned cases with survivor-approved sharing. New assignments require recorded "
        "submission consent; historical cases may not have a linked receipt. "
        "Lawyers do not receive internal audit-log entries.")
async def case_detail(case_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await review_case(db, user, case_id)
    response = CaseResponse.model_validate(case)
    if user.role == "lawyer" and not is_developer(user):
        response.audit_logs = []
    return response


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lawyer_id: UUID
    expected_lawyer_id: UUID | None = None


@router.put("/{case_id}/assignment", summary="Assign a lawyer to a case",
    description="Organization staff choose a lawyer account in the same organization. Assignment "
        "requires a verified, complete lawyer profile, recorded submission consent and the survivor's lawyer-sharing permission. "
        "The change is audited; a newly assigned case leaves the incoming queue.")
async def assign_lawyer(case_id: UUID, payload: Assignment, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await review_case(db, user, case_id, organizer=True)
    lawyer = await db.get(User, payload.lawyer_id, with_for_update=True)
    if lawyer is None or lawyer.role != "lawyer" or lawyer.organization_key != case.organization_key:
        raise HTTPException(status_code=422, detail="Choose a lawyer from this organization.")
    profile = await db.scalar(select(LawyerProfile).where(LawyerProfile.user_id == lawyer.id).with_for_update())
    if not profile_verified(profile):
        raise HTTPException(422, 'This lawyer must complete their profile and become verified before receiving a case assignment.')
    if not case.lawyer_sharing_allowed:
        raise HTTPException(status_code=409, detail="The survivor has not allowed sharing with a lawyer.")
    if not case.submission_consent_id:
        raise HTTPException(status_code=409, detail="Recorded submission consent is required before lawyer assignment.")
    if case.status in {CaseStatus.CLOSED, CaseStatus.COURT_READY}:
        raise HTTPException(status_code=409, detail="This case cannot be assigned in its current state.")
    if "expected_lawyer_id" in payload.model_fields_set and case.assigned_lawyer_id != payload.expected_lawyer_id:
        raise HTTPException(409, "Another staff member changed this assignment. Reload before assigning.")
    previous = case.assigned_lawyer_id
    if previous != lawyer.id:
        from uuid import uuid4
        case.assignment_revision = str(uuid4())
        case.legal_name_approval = None
    case.assigned_lawyer_id = lawyer.id
    if case.status in {CaseStatus.SUBMITTED, CaseStatus.UNDER_REVIEW}:
        case.status = CaseStatus.LAWYER_ASSIGNED
    await log_audit_event(db, action=AuditAction.UPDATE, resource_type="case", resource_id=case.id,
        actor_id=user.id, actor_email=user.email, description="Case lawyer assignment updated",
        details={"previous_lawyer_id": str(previous) if previous else None, "lawyer_id": str(lawyer.id)})
    if previous != lawyer.id:
        from mailer.service import enqueue
        await enqueue(db, case, lawyer.id, 'assigned_lawyer', f'assignment:{case.id}:{case.assignment_revision}:lawyer')
        await enqueue(db, case, case.user_id, 'assigned_survivor', f'assignment:{case.id}:{case.assignment_revision}:survivor')
    await db.commit()
    from mailer.service import wake
    await wake()
    return {"case_id": case.id, "lawyer_id": lawyer.id}


@router.put("/{case_id}/assessment-context", summary="Set legal-library and jurisdiction context",
    description="Organization staff set confirmed or unresolved jurisdiction and language context "
        "for the configured approved legal-library version. This does not itself start a new job. "
        "If jurisdiction remains unresolved, an assessment may summarize the report but cannot "
        "suggest applicable legal violations.")
async def configure_context(case_id: UUID, payload: AssessmentContext, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await review_case(db, user, case_id, organizer=True)
    settings = get_triage_settings()
    if payload.library_id != settings.library_id or payload.library_version != settings.library_version:
        raise HTTPException(status_code=422, detail="Use the configured legal library.")
    available = set(settings.available_jurisdictions) | {item.jurisdiction for item in settings.approved_cfa_passages
        if not item.fictional or settings.allow_fictional_sources} | {item.jurisdiction for item in settings.approved_affidavit_templates
        if not item.fictional or settings.allow_fictional_sources}
    from library.triage_sources import catalog_jurisdictions
    available |= await catalog_jurisdictions(db, settings)
    if available and any(value not in available for value in payload.jurisdictions):
        raise HTTPException(422, "Choose a configured jurisdiction.")
    case.assessment_context = payload.model_dump(mode="json")
    await log_audit_event(db, action=AuditAction.UPDATE, resource_type="case", resource_id=case.id,
        actor_id=user.id, actor_email=user.email, description="Case jurisdiction context updated",
        details={"context": case.assessment_context})
    await db.commit()
    return case.assessment_context


@router.post("/{case_id}/triage", summary="Request or retry a pilot case assessment",
    description="Organization staff request asynchronous assessment or retry a failed job. "
        "This endpoint requires the triage pilot to be enabled for the report owner, recorded "
        "submission consent and an eligible case. It returns job status, not a legal conclusion. "
        "The worker examines written report text and evidence descriptions; uploaded file "
        "contents and external links are currently marked unprocessed.")
async def request_triage(case_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await review_case(db, user, case_id, organizer=True)
    settings = get_triage_settings()
    if not settings.enabled or case.user_id not in settings.allowed_user_ids:
        raise HTTPException(status_code=503, detail="Case assessment is not enabled for this pilot.")
    if not case.submission_consent_id:
        raise HTTPException(status_code=409, detail="Recorded submission consent is required.")
    if case.status == CaseStatus.CLOSED:
        raise HTTPException(status_code=409, detail="Closed cases cannot be processed.")
    if not await assessment_allowed(db, case):
        raise HTTPException(status_code=409, detail="The survivor has not opted in to AI assessment for this report.")
    job = await enqueue_submission(db, case, settings)
    if job is None:
        raise HTTPException(status_code=409, detail="This pilot only processes allowlisted fictional test reports.")
    if job.status == "failed":
        job.status, job.attempts, job.available_after, job.error_code = "queued", 0, utcnow(), None
    await log_audit_event(db, action=AuditAction.UPDATE, resource_type="case", resource_id=case.id,
        actor_id=user.id, actor_email=user.email, description="Case assessment requested", details={"job_id": str(job.id)})
    queued = job.status == "queued"
    await db.commit()
    if queued:
        await asyncio.to_thread(wake_worker, settings)
    return {"job_id": job.id, "status": job.status}


@router.get("/{case_id}/assessment", summary="Read the latest internal case assessment",
    description="Authorized organization staff and the assigned lawyer can read the latest job "
        "status and, when complete, a draft summary, timeline, possible violations, uncertainties "
        "and report/legal references. The result includes exact retrieved source passages for "
        "review, plus model/prompt provenance. `case_preparation` contains an unsworn affidavit factual draft, "
        "a submitted-evidence inventory and lawyer clarification questions. An approved template takes priority; "
        "otherwise configured fallback produces a generic unsworn draft for review. Missing jurisdiction/details "
        "remain review requirements. No generated draft is signed, sworn or filed. `not_requested` means no job exists. These are tentative "
        "findings pending human review, not verified facts or legal advice. The survivor-facing "
        "endpoint exposes processing status only.")
async def get_assessment(case_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await review_case(db, user, case_id)
    job = await db.scalar(select(TriageJob).where(TriageJob.case_id == case_id).execution_options(populate_existing=True).order_by(TriageJob.date_added.desc(), TriageJob.id.desc()).limit(1))
    if job is None:
        return {"status": "not_requested", "assessment": None}
    from cases.story import story_changed_since_job
    if await story_changed_since_job(db, case.id, job):
        return {"status": "not_requested", "error_code": "story_changed", "assessment": None}
    record = await db.get(CaseAssessment, job.assessment_id) if job.assessment_id else None
    if record:
        from cases.draft_quality import narrative_is_clean
        if not narrative_is_clean(record.result):
            return {"status": "failed", "error_code": "draft_requires_regeneration", "assessment": None}
        if case.assessment_context and record.context != case.assessment_context:
            return {"status": "not_requested", "error_code": "context_changed", "assessment": None}
    return {"status": job.status, "error_code": job.error_code,
        "assessment": {"id": record.id, "context": record.context, "result": record.result,
            "model_id": record.model_id, "prompt_version": record.prompt_version} if record else None}


@router.get("/{case_id}/preparation", summary="Read the internal case preparation pack",
    description="Uses the same organization/assigned-lawyer authorization as case assessment. Returns the latest "
        "draft affidavit facts and rendered text, selected template or generic-fallback mode, missing details, unverified evidence inventory and lawyer "
        "clarification questions. The affidavit is unsworn and requires survivor confirmation and lawyer review. "
        "Historical assessments may return no pack; an authorized reviewer can request reprocessing. "
        "This endpoint does not create a CaseDocument, mark a case court-ready, sign, swear or file anything.")
async def get_preparation(case_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    assessment = await get_assessment(case_id, db, user)
    record = assessment["assessment"]
    return {"status": assessment["status"], "error_code": assessment.get("error_code"),
        "assessment_id": record["id"] if record else None,
        "preparation": record["result"].get("case_preparation") if record else None}
