"""Assignment-scoped lawyer workspaces. Developer exception is explicit and expiring."""
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func, and_, or_, String, case as sql_case
from sqlalchemy.ext.asyncio import AsyncSession
from cases.models.cases import Case, CaseStatus, CaseEvidence, CaseDocument
from cases.models.triage import CaseAssessment, PreparationReview, LawyerAssignmentReview
from cases.organisation import read_cases_workspace, WorkspaceCaseResponse, date_text
from cases.review import review_case, get_assessment
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.authorization import has_role, is_developer
from users.models.users import User
from triage.models import TriageJob
from triage.engine import PROMPT_VERSION, PREVIOUS_PROMPT_VERSION
from triage.cfa_engine import CFA_PROMPT_VERSION, PREVIOUS_CFA_PROMPT_VERSIONS
from messaging.models.conversation import Conversation, ConversationParticipant
from messaging.models.message import Message
from system.models.audit import AuditLog, AuditAction
from system.services.audit import log_audit_event

router = APIRouter(prefix="/review/legal", tags=["Lawyer workspace"])
Filter = Literal["all", "high-priority", "needs-review", "awaiting-response", "draft-ready"]


def scope_for(user):
    if not has_role(user, "lawyer"): raise HTTPException(403, "Lawyer access is required.")
    scope = [Case.organization_key == user.organization_key, Case.status != CaseStatus.DRAFT]
    if not is_developer(user): scope += [Case.assigned_lawyer_id == user.id, Case.lawyer_sharing_allowed.is_(True)]
    return scope


def assignment_reviewed(user):
    return select(LawyerAssignmentReview.id).where(LawyerAssignmentReview.case_id == Case.id,
        LawyerAssignmentReview.reviewer_id == user.id,
        LawyerAssignmentReview.case_hash_key == func.coalesce(Case.case_hash, ""),
        or_(LawyerAssignmentReview.assignment_revision == Case.assignment_revision,
            and_(LawyerAssignmentReview.assignment_revision.is_(None), Case.assignment_revision.is_(None)))).correlate(Case).exists()


def latest_assessment_id():
    return select(TriageJob.assessment_id).where(TriageJob.case_id == Case.id).order_by(TriageJob.date_added.desc(), TriageJob.id.desc()).limit(1).correlate(Case).scalar_subquery()


def latest_review_decision(user, kind):
    return select(sql_case((PreparationReview.reviewer_id == user.id, PreparationReview.decision), else_="other_reviewer")).where(PreparationReview.assessment_id == latest_assessment_id(),
        PreparationReview.document_type == kind).order_by(
        PreparationReview.date_added.desc(), PreparationReview.id.desc()).limit(1).correlate(Case).scalar_subquery()


def latest_corrections():
    return select(PreparationReview.reviewed_violations).where(PreparationReview.assessment_id == latest_assessment_id(),
        PreparationReview.document_type == "case_summary").order_by(PreparationReview.date_added.desc(), PreparationReview.id.desc()).limit(1).correlate(Case).scalar_subquery()


def correction_label(items):
    return "; ".join(item["category"] for item in items) if items else "No violations identified"


def unread_query(user):
    return select(Message.id).join(Conversation, Conversation.id == Message.conversation_id).join(ConversationParticipant,
        and_(ConversationParticipant.conversation_id == Conversation.id, ConversationParticipant.user_id == user.id)).where(
        Conversation.case_id == Case.id,
        or_(Conversation.case_thread_key.is_(None), Conversation.case_thread_key.endswith(":" + func.coalesce(Case.assignment_revision, "initial"), autoescape=False)), Message.sender_id != user.id,
        or_(Message.receiver_id.is_(None), Message.receiver_id == user.id),
        or_(ConversationParticipant.last_read_at.is_(None), Message.date_added > ConversationParticipant.last_read_at)).correlate(Case)


def predicates(user):
    latest_status = select(TriageJob.status).where(TriageJob.case_id == Case.id).order_by(TriageJob.date_added.desc(), TriageJob.id.desc()).limit(1).correlate(Case).scalar_subquery()
    from cases.story import current_inputs_predicate
    ready = and_(current_inputs_predicate(), latest_status == "complete", select(CaseAssessment.id).where(CaseAssessment.id == latest_assessment_id(),
        CaseAssessment.prompt_version.in_([PROMPT_VERSION, PREVIOUS_PROMPT_VERSION,
            CFA_PROMPT_VERSION, *PREVIOUS_CFA_PROMPT_VERSIONS]),
        or_(Case.assessment_context.is_(None), func.cast(Case.assessment_context, String).in_(["{}", "null"]),
            func.cast(CaseAssessment.context, String) == func.cast(Case.assessment_context, String)),
        CaseAssessment.result["case_preparation"]["affidavit"]["rendered_text"].as_string().is_not(None)).correlate(Case).exists())
    evidence = select(CaseEvidence.id).where(CaseEvidence.case_id == Case.id, CaseEvidence.status != "accepted").correlate(Case).exists()
    unreviewed = or_(~assignment_reviewed(user), evidence,
        func.coalesce(latest_review_decision(user, "case_summary"), "") != "reviewed",
        and_(ready, func.coalesce(latest_review_decision(user, "affidavit"), "") != "reviewed"))
    active = Case.status != CaseStatus.CLOSED
    return {"all": True, "high-priority": and_(active, Case.priority == "High"),
        "needs-review": and_(active, unreviewed), "awaiting-response": and_(active, unread_query(user).exists()),
        "draft-ready": and_(active, ready)}


class LegalSummary(WorkspaceCaseResponse):
    reviewed_issue: str | None = None
    assignment_reviewed: bool
    triage_reviewed: bool
    has_unread: bool
    draft_ready: bool

class LawyerPage(BaseModel):
    items: list[LegalSummary]
    counts: dict[str, int]
    total: int
    active_count: int
    limit: int
    offset: int


@router.get("/cases", response_model=LawyerPage, summary="List only currently assigned and shared cases",
    description="Filters, totals and pagination use current assignment, organization and survivor sharing. Ordinary lawyers never receive other lawyers' case IDs. The configured expiring developer capability remains an explicit exception.")
async def legal_cases(response: Response, filter: Filter = "all", sort: Literal["recent", "reported", "priority"] = "recent",
    limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0), case_status: Literal["all", "submitted", "under_review", "lawyer_assigned", "evidence_verified", "court_ready", "closed"] = "all", db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    scope = scope_for(user); response.headers["Cache-Control"] = "private, no-store"
    if case_status != "all": scope += [Case.status == case_status]
    rules = predicates(user)
    counts = {name: await db.scalar(select(func.count(Case.id)).where(*scope, rule)) or 0 for name, rule in rules.items()}
    # The same display serializer supplies organization and lawyer columns, with a different trusted scope.
    page = await read_cases_workspace(db, user, sort="newest", limit=limit, offset=offset,
        extra_scope=(*scope, rules[filter]), order_mode=sort, lawyer_view=True)
    active = await db.scalar(select(func.count(Case.id)).where(*scope, Case.status != "closed")) or 0
    states = (await db.execute(select(Case.id, assignment_reviewed(user), latest_review_decision(user, "case_summary"),
        unread_query(user).exists(), rules["draft-ready"], latest_corrections()).where(Case.id.in_([UUID(item["id"]) for item in page["items"]])))).all() if page["items"] else []
    state_map = {str(item[0]): item for item in states}
    for item in page["items"]:
        state = state_map[item["id"]]
        item["reviewed_issue"] = correction_label(state[5]) if state[5] is not None and item["has_current_assessment"] else None
        item.update(assignment_reviewed=bool(state[1]), triage_reviewed=state[2] == "reviewed", has_unread=bool(state[3]), draft_ready=bool(state[4]))
    return {**page, "counts": counts, "total": counts[filter], "active_count": active}


async def lawyer_case(db, user, case_id):
    scope_for(user)
    case = await review_case(db, user, case_id)
    if not is_developer(user) and case.assigned_lawyer_id != user.id: raise HTTPException(404, "Case was not found.")
    return case


class TestimonyItem(BaseModel):
    id: UUID
    text: str | None
    platform: str | None
    has_attachment: bool

class EvidenceItem(BaseModel):
    id: UUID
    kind: str
    context: str | None
    status: str
    filename: str | None

class ConversationItem(BaseModel):
    text: str
    at: str
    from_me: bool

class LawyerDetail(BaseModel):
    viewer_id: UUID
    case: LegalSummary
    id: UUID
    case_hash_key: str
    assignment_revision: str | None
    assignment_reviewed: bool
    assessment: dict
    reviews: dict
    evidence_reviewed: bool
    affidavit_finalised: bool
    testimonies: list[TestimonyItem]
    evidence: list[EvidenceItem]
    messages: list[ConversationItem]
    unread_conversations: int
    closed: bool

class DashboardAttention(WorkspaceCaseResponse):
    reviewed_issue: str | None = None
    has_unread: bool


class DashboardActivity(BaseModel):
    id: UUID
    case_id: UUID
    description: str
    at: str


class LawyerDashboard(BaseModel):
    generated_at: datetime
    attention_total: int
    assessments_pending: int
    active: int
    high_priority: int
    pending_review: int
    unread_messages: int
    evidence_pending: int
    drafts_ready: int
    drafts_pending: int
    attention: list[DashboardAttention]
    activities: list[DashboardActivity]


@router.get("/cases/{case_id}", response_model=LawyerDetail, summary="Read the assigned case workspace and review state",
    description="Includes saved testimony, evidence metadata, current validated analysis/timeline/source passages, document review status and only conversations in which this lawyer participates. Raw internal audit payloads and storage URLs are excluded. Every read rechecks current assignment and sharing.")
async def legal_detail(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await lawyer_case(db, user, case_id); response.headers["Cache-Control"] = "private, no-store"
    assessment = await get_assessment(case_id, db, user)
    record = assessment["assessment"] if assessment["status"] == "complete" else None
    review = await db.scalar(select(LawyerAssignmentReview).where(LawyerAssignmentReview.case_id == case.id,
        LawyerAssignmentReview.reviewer_id == user.id, LawyerAssignmentReview.case_hash_key == (case.case_hash or ""),
        LawyerAssignmentReview.assignment_revision == case.assignment_revision).order_by(LawyerAssignmentReview.date_added.desc()).limit(1))
    reviews = {}
    if record:
        records = (await db.scalars(select(PreparationReview).where(PreparationReview.assessment_id == record["id"]).order_by(
            PreparationReview.date_added.desc(), PreparationReview.id.desc()))).all()
        for item in records: reviews.setdefault(item.document_type, {"id": str(item.id), "decision": item.decision,
            "by_current_user": item.reviewer_id == user.id, "reviewed_violations": item.reviewed_violations, "notes": item.notes})
    messages = (await db.execute(select(Message.content, Message.date_added, Message.sender_id).join(Conversation,
        Conversation.id == Message.conversation_id).join(ConversationParticipant, and_(ConversationParticipant.conversation_id == Conversation.id,
        ConversationParticipant.user_id == user.id)).where(Conversation.case_id == case.id,
        or_(Conversation.case_thread_key.is_(None), Conversation.case_thread_key == f'{case.id}:{case.assigned_lawyer_id}:{case.assignment_revision or "initial"}'),
        or_(Message.receiver_id.is_(None), Message.receiver_id == user.id, Message.sender_id == user.id)).order_by(Message.date_added.desc(), Message.id.desc()).limit(50))).all()
    unread = await db.scalar(select(func.count()).select_from(Case).where(Case.id == case.id, unread_query(user).exists())) or 0
    row = (await read_cases_workspace(db, user, limit=1, extra_scope=(Case.id == case.id,), lawyer_view=True))["items"][0]
    corrections = reviews.get("case_summary", {}).get("reviewed_violations")
    row["reviewed_issue"] = correction_label(corrections) if corrections is not None else None
    row.update(assignment_reviewed=review is not None,
        triage_reviewed=bool(reviews.get("case_summary", {}).get("by_current_user") and reviews["case_summary"]["decision"] == "reviewed"),
        has_unread=bool(unread), draft_ready=bool(record and record["result"].get("case_preparation", {}).get("affidavit", {}).get("rendered_text")))
    return {"viewer_id": user.id, "case": row, "id": str(case.id), "case_hash_key": case.case_hash or "", "assignment_revision": case.assignment_revision,
        "assignment_reviewed": review is not None, "assessment": assessment, "reviews": reviews,
        "evidence_reviewed": bool(case.evidences) and all(item.status == "accepted" for item in case.evidences),
        "affidavit_finalised": any(item.type == "affidavit" and item.status == "filed" for item in case.documents),
        "testimonies": [{"id": str(item.id), "text": item.text, "platform": item.platform, "has_attachment": item.media_id is not None} for item in case.testimonies],
        "evidence": [{"id": str(item.id), "kind": item.variant, "context": item.context, "status": item.status,
            "filename": item.media.original_filename if item.media else None} for item in case.evidences],
        "messages": [{"text": item.content or "Attachment message", "at": date_text(item.date_added), "from_me": item.sender_id == user.id} for item in reversed(messages)],
        "unread_conversations": unread,
        "closed": case.status == "closed"}


class AssignmentAcknowledgement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_hash_key: str = Field(max_length=64)
    assignment_revision: str | None = Field(default=None, max_length=36)


@router.post("/cases/{case_id}/assignment-review", summary="Persist the lawyer's case-assignment review",
    description="Records review for this lawyer, current case contents and assignment revision. Does not verify evidence, confirm AI output, mark court-ready or change case status.")
async def acknowledge_assignment(case_id: UUID, payload: AssignmentAcknowledgement, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await lawyer_case(db, user, case_id)
    if case.status == "closed": raise HTTPException(409, "Closed cases are read-only.")
    if payload.case_hash_key != (case.case_hash or "") or payload.assignment_revision != case.assignment_revision:
        raise HTTPException(409, "The case or assignment changed. Reload before reviewing.")
    db.add(LawyerAssignmentReview(case_id=case.id, reviewer_id=user.id, case_hash_key=payload.case_hash_key,
        assignment_revision=payload.assignment_revision))
    await log_audit_event(db, action=AuditAction.UPDATE, resource_type="case", resource_id=case.id,
        actor_id=user.id, actor_email=user.email, description="Lawyer case assignment reviewed", details={"assignment_revision": case.assignment_revision})
    await db.commit()
    return {"reviewed": True}


@router.get("/dashboard", response_model=LawyerDashboard, summary="Read assignment-scoped lawyer metrics and attention queue",
    description="Current shared assignments only, scoped to organization and lawyer; the configured expiring developer exception remains explicit. Totals cover all matching records; previews contain at most ten items. Pending review counts cases, evidence pending counts evidence items, unread counts messages in current case conversations. Attention includes pending reviews, high priority or unread conversations, excludes closed cases. Activity uses saved case audit events. No database migration is required.")
async def dashboard(response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    scope = scope_for(user); response.headers["Cache-Control"] = "private, no-store"
    rules = predicates(user)
    counts = {name: await db.scalar(select(func.count(Case.id)).where(*scope, rule)) or 0 for name, rule in rules.items()}
    active = await db.scalar(select(func.count(Case.id)).where(*scope, Case.status != "closed")) or 0
    unread = await db.scalar(select(func.count(Message.id)).select_from(Message).join(Conversation, Conversation.id == Message.conversation_id)
        .join(ConversationParticipant, and_(ConversationParticipant.conversation_id == Conversation.id, ConversationParticipant.user_id == user.id))
        .join(Case, Case.id == Conversation.case_id).where(*scope,
            or_(Conversation.case_thread_key.is_(None), Conversation.case_thread_key.endswith(":" + func.coalesce(Case.assignment_revision, "initial"), autoescape=False)), Message.sender_id != user.id,
            or_(Message.receiver_id.is_(None), Message.receiver_id == user.id),
            or_(ConversationParticipant.last_read_at.is_(None), Message.date_added > ConversationParticipant.last_read_at))) or 0
    attention_rule = or_(rules["needs-review"], rules["high-priority"], rules["awaiting-response"])
    attention_total = await db.scalar(select(func.count(Case.id)).where(*scope, attention_rule)) or 0
    attention = await read_cases_workspace(db, user, limit=10, offset=0, order_mode="recent", extra_scope=(*scope, attention_rule), lawyer_view=True)
    ids = [UUID(item["id"]) for item in attention["items"]]
    states = (await db.execute(select(Case.id, unread_query(user).exists(), latest_corrections()).where(Case.id.in_(ids)))).all() if ids else []
    state_map = {str(row[0]): row for row in states}
    for item in attention["items"]:
        state = state_map[item["id"]]
        item["has_unread"] = bool(state[1])
        item["reviewed_issue"] = correction_label(state[2]) if state[2] is not None and item["has_current_assessment"] else None
    assessments_pending = await db.scalar(select(func.count(Case.id)).where(*scope, Case.status != "closed",
        func.coalesce(latest_review_decision(user, "case_summary"), "") != "reviewed")) or 0
    evidence_count = await db.scalar(select(func.count(CaseEvidence.id)).join(Case, Case.id == CaseEvidence.case_id).where(*scope, CaseEvidence.status != "accepted", Case.status != "closed")) or 0
    logs = (await db.execute(select(AuditLog.id, AuditLog.date_added, AuditLog.description, AuditLog.action, Case.id.label("case_id"), Case.case_no).join(Case,
        func.replace(AuditLog.resource_id, "-", "") == func.replace(func.cast(Case.id, String), "-", "")).where(*scope, AuditLog.resource_type == "case")
        .order_by(AuditLog.date_added.desc(), AuditLog.id.desc()).limit(10))).all()
    from cases.organisation import activity_title
    return {"generated_at": datetime.now(timezone.utc), "attention_total": attention_total, "assessments_pending": assessments_pending,
        "active": active, "high_priority": counts["high-priority"], "pending_review": counts["needs-review"], "unread_messages": unread,
        "evidence_pending": evidence_count, "drafts_ready": counts["draft-ready"], "drafts_pending": await db.scalar(select(func.count(Case.id)).where(*scope, rules["draft-ready"], func.coalesce(latest_review_decision(user, "affidavit"), "") != "reviewed")) or 0, "attention": attention["items"],
        "activities": [{"id": str(log.id), "case_id": str(log.case_id), "description": activity_title(log) + " — Case " + log.case_no,
            "at": date_text(log.date_added)} for log in logs]}
