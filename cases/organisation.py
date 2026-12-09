"""Database-backed organization Cases screen. No sample rows or inferred identity."""
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, func, String, and_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from cases.models.cases import Case, CaseStatus, Testimony
from cases.models.triage import CaseAssessment, CaseConsent
from cases.narrative_summary import CaseNarrative, case_narrative, current_assessment_result
from cases.review import review_case
from configs.triage import get_triage_settings
from includes.utils.database import get_db
from system.models.audit import AuditLog, AuditAction
from system.services.audit import log_audit_event
from users.dependencies import get_current_user
from users.authorization import has_role
from users.models.users import User
from users.identity import survivor_display_name
from users.models.lawyer_profile import LawyerProfile, eligible_profile
from triage.models import TriageJob

router = APIRouter(prefix="/review/organisation", tags=["Organization case workspace"])


def awaiting_assignment():
    return and_(Case.assigned_lawyer_id.is_(None), Case.status.in_([CaseStatus.SUBMITTED, CaseStatus.UNDER_REVIEW]))


FILTERS = {
    "all": lambda: True,
    "unassigned": awaiting_assignment,
    "assigned": lambda: Case.assigned_lawyer_id.is_not(None),
    "in-progress": lambda: Case.status.in_([CaseStatus.UNDER_REVIEW, CaseStatus.EVIDENCE_VERIFIED]),
    "court-ready": lambda: Case.status == CaseStatus.COURT_READY,
    "closed": lambda: Case.status == CaseStatus.CLOSED,
}
STATUS = {"submitted": "New", "lawyer_assigned": "Assigned", "under_review": "In progress",
    "evidence_verified": "In progress", "court_ready": "Court ready", "closed": "Closed"}


def staff(user):
    if not has_role(user, "organisation"):
        raise HTTPException(403, "Organization staff access is required.")


def date_text(value):
    if value is None: return None
    return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value).isoformat()


def activity_title(log):
    description = log.description or ""
    for prefix, title in [("Organization opened report", "Report opened by staff"), ("Lawyer case assignment reviewed", "Case assignment reviewed"), ("Case lawyer assignment", "Lawyer assigned"), ("Case jurisdiction", "Jurisdiction updated"),
        ("Case intake", "Case details reviewed"), ("Case document review", "Document review saved"),
        ("Case document downloaded", "Document downloaded"), ("Case assessment requested", "Assessment requested")]:
        if description.startswith(prefix): return title
    if log.action == "submit": return "Case submitted by survivor"
    return "Case updated"


class ActivityResponse(BaseModel):
    title: str
    description: str
    at: datetime | None

class WorkspaceCaseResponse(CaseNarrative):
    id: UUID
    case_no: str
    alias: str
    survivor_alias: str | None
    issue_type: str | None
    suggested_issue: str | None
    submitted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    assigned_lawyer_id: UUID | None
    lawyer: str | None
    status: CaseStatus
    status_label: Literal["New", "Assigned", "In progress", "Court ready", "Closed"]
    priority: Literal["High", "Medium", "Low"] | None
    evidence_count: int
    testimony_received: bool
    latest_update: ActivityResponse
    activities: list[ActivityResponse]
    lawyer_sharing_allowed: bool
    consent_recorded: bool
    assessment_context: dict
    assessment_status: str

class WorkspacePageResponse(BaseModel):
    items: list[WorkspaceCaseResponse]
    counts: dict[str, int]
    total: int
    limit: int
    offset: int

class LawyerOption(BaseModel):
    id: UUID
    name: str

class WorkspaceOptionsResponse(BaseModel):
    lawyers: list[LawyerOption]
    jurisdictions: list[str]
    library_id: str
    library_version: str
    fictional_pilot: bool


@router.get("/cases", response_model=WorkspacePageResponse, summary="Read the paginated organization Cases screen",
    description="Returns the scoped case queue, including a concise AI snapshot and summary when a current, consented draft is available. Testimony is never substituted for a missing summary.")
async def cases_workspace(response: Response, filter: Literal["all", "unassigned", "assigned", "in-progress", "court-ready", "closed"] = "all",
    sort: Literal["newest", "oldest"] = "newest", limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    staff(user); response.headers["Cache-Control"] = "private, no-store"
    return await read_cases_workspace(db, user, filter=filter, sort=sort, limit=limit, offset=offset)


@router.get("/cases/{case_id}", response_model=WorkspaceCaseResponse,
    summary="Open a submitted case directly in the organization workspace")
async def case_workspace_detail(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user)):
    staff(user)
    response.headers["Cache-Control"] = "private, no-store"
    page = await read_cases_workspace(db, user, limit=1, extra_scope=(Case.id == case_id,))
    if not page["items"]:
        raise HTTPException(404, "Case not found.")
    return page["items"][0]


@router.post("/cases/{case_id}/opened", summary="Acknowledge opening a new report",
    description="Same-organization staff only. Moves a submitted report into initial review once, without assigning a lawyer or marking any evidence, testimony or legal assessment reviewed. Queue reads and link prefetches do not acknowledge reports.")
async def acknowledge_report(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user)):
    staff(user)
    case = await review_case(db, user, case_id, organizer=True)
    if case.status == CaseStatus.SUBMITTED:
        case.status = CaseStatus.UNDER_REVIEW
        await log_audit_event(db, action=AuditAction.UPDATE, resource_type="case", resource_id=case.id,
            actor_id=user.id, actor_email=user.email, description="Organization opened report",
            details={"previous_status": "submitted", "status": "under_review"})
        await db.commit()
    return await case_workspace_detail(case_id, response, db, user)


async def read_cases_workspace(db, user, *, filter="all", sort="newest", limit=25, offset=0, extra_scope=(), order_mode="reported", lawyer_view=False):
    scope = [Case.organization_key == user.organization_key, Case.status != CaseStatus.DRAFT, *extra_scope]
    counts = {name: await db.scalar(select(func.count(Case.id)).where(*scope, rule())) or 0 for name, rule in FILTERS.items()}
    submission_time = select(func.min(AuditLog.date_added)).where(AuditLog.resource_type == "case",
        AuditLog.resource_id == func.cast(Case.id, String), AuditLog.action == "submit").correlate(Case).scalar_subquery()
    sort_time = func.coalesce(Case.submitted_at, submission_time, Case.date_added)
    if order_mode == "recent": sort_time = Case.last_updated
    order = sort_time.desc() if sort == "newest" else sort_time.asc()
    from sqlalchemy import case as sql_case
    orders = [sql_case((Case.priority == "High", 0), (Case.priority == "Medium", 1), (Case.priority == "Low", 2), else_=3), order] if order_mode == "priority" else [order]
    cases = (await db.scalars(select(Case).where(*scope, FILTERS[filter]()).options(
        selectinload(Case.testimonies), selectinload(Case.evidences)).order_by(*orders, Case.date_added.desc() if sort == "newest" else Case.date_added.asc(), Case.id).limit(limit).offset(offset))).all()
    ids = [case.id for case in cases]
    lawyer_ids = {case.assigned_lawyer_id for case in cases if case.assigned_lawyer_id}
    owner_ids = {case.user_id for case in cases if case.user_id}
    aliases = dict((await db.execute(select(User.id, User.survivor_alias).where(User.id.in_(owner_ids)))).all()) if owner_ids else {}
    lawyers = {item.id: item for item in (await db.scalars(select(User).where(User.id.in_(lawyer_ids)))).all()} if lawyer_ids else {}
    ranked_logs = select(AuditLog.id, func.row_number().over(partition_by=AuditLog.resource_id,
        order_by=(AuditLog.date_added.desc(), AuditLog.id.desc())).label("position")).where(AuditLog.resource_type == "case",
        AuditLog.resource_id.in_([str(id) for id in ids])).subquery()
    logs = (await db.scalars(select(AuditLog).join(ranked_logs, ranked_logs.c.id == AuditLog.id)
        .where(ranked_logs.c.position <= 20).order_by(AuditLog.date_added.desc(), AuditLog.id.desc()))).all() if ids else []
    submitted_dates = dict((await db.execute(select(AuditLog.resource_id, func.min(AuditLog.date_added)).where(
        AuditLog.resource_type == "case", AuditLog.action == "submit", AuditLog.resource_id.in_([str(id) for id in ids]))
        .group_by(AuditLog.resource_id))).all()) if ids else {}
    ranked_jobs = select(TriageJob.id, func.row_number().over(partition_by=TriageJob.case_id,
        order_by=(TriageJob.date_added.desc(), TriageJob.id.desc())).label("position")).where(TriageJob.case_id.in_(ids)).subquery()
    jobs = (await db.scalars(select(TriageJob).join(ranked_jobs, ranked_jobs.c.id == TriageJob.id)
        .where(ranked_jobs.c.position == 1))).all() if ids else []
    latest = {}
    for job in jobs: latest.setdefault(job.case_id, job)
    assessments = {item.id: item for item in (await db.scalars(select(CaseAssessment).where(CaseAssessment.id.in_(
        [job.assessment_id for job in latest.values() if job.assessment_id])))).all()} if latest else {}
    consent_ids = {case.submission_consent_id for case in cases if case.submission_consent_id}
    consents = {item.id: item for item in (await db.scalars(select(CaseConsent).where(CaseConsent.id.in_(consent_ids)))).all()} if consent_ids else {}
    from cases.story import current_inputs_predicate
    stale_ids = set((await db.scalars(select(Case.id).where(Case.id.in_(ids), ~current_inputs_predicate()))).all()) if ids else set()
    items = []
    for case in cases:
        case_logs = [log for log in logs if log.resource_id == str(case.id)]
        submitted = case.submitted_at
        if submitted is None:
            if str(case.id) in submitted_dates: submitted = submitted_dates[str(case.id)]
            else:
                for event in case.audit_logs or []:
                    if event.get("action") == "case_submitted":
                        try: submitted = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
                        except (ValueError, KeyError, TypeError): pass
                        break
        job = latest.get(case.id); assessment = assessments.get(job.assessment_id) if job else None
        stale = case.id in stale_ids
        result = current_assessment_result(case, job, assessment, stale=stale)
        proposed = [item["category"] for item in result.get("possible_violations", [])]
        narrative = (CaseNarrative(case_snapshot=None, summary=None, summary_origin=None, summary_status="not_ready")
            if lawyer_view and (case.assigned_lawyer_id != user.id or not case.lawyer_sharing_allowed)
            else case_narrative(case, consents.get(case.submission_consent_id), job, assessment, result, stale=stale))
        lawyer = lawyers.get(case.assigned_lawyer_id)
        activities = [{"title": activity_title(log), "description": activity_title(log), "at": date_text(log.date_added)} for log in case_logs[:20]]
        items.append({"id": str(case.id), "case_no": case.case_no,
            "alias": survivor_display_name(case, aliases.get(case.user_id)), "survivor_alias": aliases.get(case.user_id) or case.survivor_alias,
            "issue_type": case.issue_type, "suggested_issue": "; ".join(proposed)[:300] or None,
            **narrative.model_dump(),
            "has_current_assessment": bool(result),
            "submitted_at": date_text(submitted), "created_at": date_text(case.date_added), "updated_at": date_text(case.last_updated),
            "assigned_lawyer_id": str(case.assigned_lawyer_id) if case.assigned_lawyer_id else None,
            "lawyer": " ".join(value for value in [lawyer.first_name, lawyer.last_name] if value) or "Lawyer " + str(lawyer.id)[:8] if lawyer else None,
            "status": case.status, "status_label": STATUS[case.status], "priority": case.priority,
            "evidence_count": len(case.evidences), "testimony_received": bool(case.testimonies),
            "latest_update": activities[0] if activities else {"title": "Case record updated", "description": "Case record updated", "at": date_text(case.last_updated)},
            "activities": activities, "lawyer_sharing_allowed": case.lawyer_sharing_allowed,
            "consent_recorded": case.submission_consent_id is not None,
            "assessment_context": case.assessment_context or {}, "assessment_status": job.status if job and not stale else "not_requested"})
    return {"items": items, "counts": counts, "total": counts[filter], "limit": limit, "offset": offset}


@router.get("/options", response_model=WorkspaceOptionsResponse, summary="List verified same-organization lawyers and configured legal jurisdictions")
async def options(response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    staff(user); response.headers["Cache-Control"] = "private, no-store"
    lawyers = (await db.scalars(select(User).join(LawyerProfile, LawyerProfile.user_id == User.id).where(User.organization_key == user.organization_key, User.role == "lawyer", eligible_profile()).order_by(User.first_name, User.id))).all()
    settings = get_triage_settings()
    from library.triage_sources import catalog_jurisdictions
    catalogue_jurisdictions = await catalog_jurisdictions(db, settings)
    jurisdictions = sorted(set([item.jurisdiction for item in settings.approved_cfa_passages if not item.fictional or settings.allow_fictional_sources]
        + [item.jurisdiction for item in settings.approved_affidavit_templates if not item.fictional or settings.allow_fictional_sources]
        + settings.available_jurisdictions + list(catalogue_jurisdictions)))
    return {"lawyers": [{"id": str(item.id), "name": " ".join(filter(None, [item.first_name, item.last_name])) or "Lawyer " + str(item.id)[:8]} for item in lawyers],
        "jurisdictions": jurisdictions, "library_id": settings.library_id, "library_version": settings.library_version,
        "fictional_pilot": settings.fictional_reports_only}


class IntakeReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_updated_at: datetime
    survivor_alias: str | None = Field(None, max_length=120, json_schema_extra={"deprecated": True}, description="Read-only survivor identity. Older clients may send the unchanged value.")
    issue_type: str | None = Field(None, max_length=150)
    priority: Literal["High", "Medium", "Low"] | None = None

    @model_validator(mode="after")
    def clean(self):
        for name in ["survivor_alias", "issue_type"]:
            value = getattr(self, name)
            if value is not None:
                if any(ord(char) < 32 for char in value): raise ValueError("Remove control characters")
                setattr(self, name, value.strip() or None)
        return self


@router.patch("/cases/{case_id}/intake", summary="Record staff-reviewed issue type and priority; survivor alias is read-only")
async def update_intake(case_id: UUID, payload: IntakeReview, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await review_case(db, user, case_id, organizer=True)
    if case.status == CaseStatus.CLOSED: raise HTTPException(409, "Closed cases are read-only.")
    actual = date_text(case.last_updated)
    if datetime.fromisoformat(actual) != payload.expected_updated_at:
        raise HTTPException(409, "Another staff member changed this case. Reload before saving.")
    owner = await db.get(User, case.user_id) if case.user_id else None
    current_alias = (owner.survivor_alias if owner else None) or case.survivor_alias
    if "survivor_alias" in payload.model_fields_set and payload.survivor_alias != current_alias:
        raise HTTPException(409, "The survivor manages their alias in their profile. Reload the case to see their current alias.")
    for name in ["issue_type", "priority"]: setattr(case, name, getattr(payload, name))
    await log_audit_event(db, action=AuditAction.UPDATE, resource_type="case", resource_id=case.id,
        actor_id=user.id, actor_email=user.email, description="Case intake details reviewed", details={"fields": ["issue_type", "priority"]})
    await db.commit()
    return {"case_id": str(case.id)}
