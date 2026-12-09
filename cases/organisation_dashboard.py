"""Organization Overview: scoped aggregates and bounded database-backed previews."""
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, func, and_, or_, case as sql_case
from sqlalchemy.ext.asyncio import AsyncSession

from cases.models.cases import Case, CaseStatus
from cases.narrative_summary import CaseSnapshot
from cases.organisation import staff, read_cases_workspace, date_text, awaiting_assignment
from includes.utils.database import get_db
from triage.models import TriageJob
from users.dependencies import get_current_user
from users.models.users import User
from users.models.lawyer_profile import LawyerProfile, eligible_profile

router = APIRouter(prefix='/review/organisation', tags=['Organization case workspace'])


class OverviewCounts(BaseModel):
    new_submissions: int = Field(description='Cases currently in submitted status; not a daily count.')
    awaiting_assignment: int = Field(description='Unassigned submitted or under-review cases, including consent/sharing blockers.')
    active: int = Field(description='All non-draft, non-closed cases, including court-ready cases.')
    closed: int
    survivor_accounts: int = Field(description='Current survivor accounts in this organization.')
    accounts_without_reports: int = Field(description='Survivor accounts with no saved report in this organization.')
    draft_reports: int = Field(description='Total saved drafts; no draft records are returned.')


class AwaitingCase(CaseSnapshot):
    id: UUID
    case_no: str
    alias: str
    issue_type: str | None
    suggested_issue: str | None
    submitted_at: str | None
    priority: Literal['High', 'Medium', 'Low'] | None
    consent_recorded: bool
    lawyer_sharing_allowed: bool


class Workload(BaseModel):
    id: UUID
    name: str
    active_cases: int
    verified: bool = Field(description='Profile completion eligibility; not a capacity or licence-validation claim.')


class Attention(BaseModel):
    case_id: UUID
    case_no: str
    reason: Literal['assessment_failed', 'sharing_required', 'high_priority_unassigned']
    updated_at: str


class OrganizationOverview(BaseModel):
    generated_at: datetime
    counts: OverviewCounts
    awaiting_cases: list[AwaitingCase]
    lawyer_workload: list[Workload]
    attention: list[Attention]


@router.get('/dashboard', response_model=OrganizationOverview, summary='Read the live organization Overview',
    description='Organization-scoped intake totals and submitted-case statistics. Survivor accounts, accounts without a saved report, and drafts are counts only. No draft details or survivor account identities are returned. Lists are bounded to five cases, five lawyers and five attention items. New submissions means current submitted status; active includes court-ready cases. Workload counts current non-closed assignments and verification denotes profile completion, not availability. Missing historical submission dates/priority remain null.')
async def overview(response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    staff(user)
    response.headers['Cache-Control'] = 'private, no-store'
    case_scope = Case.organization_key == user.organization_key
    active = Case.status.not_in([CaseStatus.DRAFT, CaseStatus.CLOSED])
    awaiting = awaiting_assignment()
    new_submissions, awaiting_count, active_count, closed, draft_reports = (await db.execute(select(
        func.count(Case.id).filter(Case.status == CaseStatus.SUBMITTED),
        func.count(Case.id).filter(awaiting),
        func.count(Case.id).filter(active),
        func.count(Case.id).filter(Case.status == CaseStatus.CLOSED),
        func.count(Case.id).filter(Case.status == CaseStatus.DRAFT),
    ).where(case_scope))).one()
    has_report = select(Case.id).where(case_scope, Case.user_id == User.id).exists()
    survivor_accounts, accounts_without_reports = (await db.execute(select(
        func.count(User.id),
        func.count(User.id).filter(~has_report),
    ).where(User.organization_key == user.organization_key, User.role == 'survivor'))).one()
    # Reuse the Cases serializer's source validation, alias and historical date rules.
    queue = await read_cases_workspace(db, user, extra_scope=(awaiting,), limit=5, sort='newest')
    workload_count = func.count(Case.id)
    lawyers = (await db.execute(select(User.id, User.first_name, User.last_name, eligible_profile(), workload_count)
        .outerjoin(LawyerProfile, LawyerProfile.user_id == User.id)
        .outerjoin(Case, and_(Case.assigned_lawyer_id == User.id, case_scope, active))
        .where(User.role == 'lawyer', User.organization_key == user.organization_key)
        .group_by(User.id, LawyerProfile.id)
        .order_by(workload_count.desc(), User.first_name, User.id).limit(5))).all()
    latest_status = select(TriageJob.status).where(TriageJob.case_id == Case.id).order_by(
        TriageJob.date_added.desc(), TriageJob.id.desc()).limit(1).correlate(Case).scalar_subquery()
    failed = latest_status == 'failed'
    blocked = and_(awaiting, or_(Case.submission_consent_id.is_(None), Case.lawyer_sharing_allowed.is_(False)))
    high_priority = and_(awaiting, Case.priority == 'High')
    reason = sql_case((failed, 'assessment_failed'), (blocked, 'sharing_required'), else_='high_priority_unassigned')
    attention = (await db.execute(select(Case.id, Case.case_no, reason, Case.last_updated).where(
        case_scope, active, or_(failed, blocked, high_priority)).order_by(
        sql_case((failed, 0), (blocked, 1), else_=2), Case.last_updated.desc(), Case.id).limit(5))).all()
    return OrganizationOverview(
        generated_at=datetime.now(timezone.utc),
        counts=OverviewCounts(new_submissions=new_submissions, awaiting_assignment=awaiting_count,
                              active=active_count, closed=closed, survivor_accounts=survivor_accounts,
                              accounts_without_reports=accounts_without_reports, draft_reports=draft_reports),
        awaiting_cases=[AwaitingCase(**{key: row[key] for key in AwaitingCase.model_fields}) for row in queue['items']],
        lawyer_workload=[Workload(id=row[0], name=' '.join(filter(None, [row[1], row[2]])) or 'Lawyer '+str(row[0])[:8],
                                 verified=bool(row[3]), active_cases=row[4]) for row in lawyers],
        attention=[Attention(case_id=row[0], case_no=row[1], reason=row[2], updated_at=date_text(row[3])) for row in attention],
    )
