"""Owner-only presentation metadata and private file access for survivor case tabs."""
from urllib.parse import quote
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from cases.models.cases import Case, CaseDocument, CaseEvidence, Testimony
from cases.models.triage import CaseAssessment, CaseConsent, LawyerAssignmentReview
from cases.narrative_summary import CaseSnapshot, case_narrative, current_assessment_result
from cases.story import story_changed_since_job
from includes.services import get_storage_service
from includes.schemas import TimestampResponse
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.models.users import User
from users.identity import survivor_display_name
from datetime import datetime, timezone
from system.models.audit import AuditAction
from system.services.audit import log_audit_event
from triage.models import TriageJob

router = APIRouter(prefix="/cases", tags=["Survivor case workspace"])

class AssignedAdvisor(BaseModel):
    name: str
    average_reply_minutes: int | None = None

class SurvivorUpdate(BaseModel):
    text: str
    at: str

class SurvivorWorkspace(TimestampResponse, CaseSnapshot):
    alias: str
    status: str
    status_text: str
    lawyer_reviewed: bool
    action_needed: bool
    latest_update: SurvivorUpdate
    submitted_at: datetime | None
    advisor: AssignedAdvisor | None

async def owned_case(db, user, case_id):
    case = await db.scalar(select(Case).where(Case.id == case_id, Case.user_id == user.id).options(
        selectinload(Case.testimonies).selectinload(Testimony.media),
        selectinload(Case.evidences).selectinload(CaseEvidence.media),
        selectinload(Case.documents).selectinload(CaseDocument.media)))
    if case is None:
        raise HTTPException(404, "Case was not found.")
    return case

@router.get("/{case_id}/survivor-workspace", response_model=SurvivorWorkspace,
    summary="Read my case snapshot and status",
    description="Owner-only. Returns a brief AI snapshot when available, the assigned lawyer's display name and submission time. "
        "Does not expose lawyer contact details, internal assessments, notes, or draft preparation documents.")
async def workspace(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await owned_case(db, user, case_id)
    advisor = await db.get(User, case.assigned_lawyer_id) if case.assigned_lawyer_id else None
    name = " ".join(part for part in [advisor.first_name, advisor.last_name] if part) if advisor else ""
    response.headers["Cache-Control"] = "private, no-store"
    def aware(value): return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    events = [(aware(case.last_updated), "Case status: " + case.status.replace("_", " ") + ".")]
    for collection, label in [(case.evidences, "Evidence added to your case."), (case.documents, "A case document was added."), (case.testimonies, "Your testimony was updated.")]:
        events.extend((aware(item.last_updated), label) for item in collection)
    for event in case.audit_logs or []:
        if event.get('action') == 'case_progress_updated' and event.get('public_message'):
            try: events.append((aware(datetime.fromisoformat(event['timestamp'])), event['public_message']))
            except (KeyError, ValueError, TypeError): pass
    average_reply_minutes = None
    # Only the current assignment's private thread is relevant to the survivor.
    if case.lawyer_sharing_allowed and case.assigned_lawyer_id:
        from messaging.models.conversation import Conversation
        from messaging.models.message import Message
        key = f'{case.id}:{case.assigned_lawyer_id}:{case.assignment_revision or "initial"}'
        message = await db.scalar(select(Message).join(Conversation, Message.conversation_id == Conversation.id).where(Conversation.case_thread_key == key).order_by(Message.date_added.desc(), Message.id.desc()).limit(1))
        history = (await db.scalars(select(Message).join(Conversation, Message.conversation_id==Conversation.id).where(Conversation.case_thread_key==key).order_by(Message.date_added.desc(),Message.id.desc()).limit(100))).all()
        pending = None
        waits = []
        for entry in reversed(history):
            if entry.sender_id == user.id and pending is None:
                pending = aware(entry.date_added)
            elif entry.sender_id == case.assigned_lawyer_id and pending is not None:
                waits.append(max(0, (aware(entry.date_added)-pending).total_seconds()/60)); pending = None
        if waits:
            average_reply_minutes = round(sum(waits)/len(waits))
        if message:
            events.append((aware(message.date_added), "You sent a message." if message.sender_id == user.id else "Your assigned lawyer sent you a message."))
    reviewed = await db.scalar(select(LawyerAssignmentReview.id).where(
        LawyerAssignmentReview.case_id == case.id,
        LawyerAssignmentReview.reviewer_id == case.assigned_lawyer_id,
        LawyerAssignmentReview.assignment_revision == case.assignment_revision,
        LawyerAssignmentReview.case_hash_key == (case.case_hash or '')
    ).limit(1)) if advisor and case.lawyer_sharing_allowed else None
    status_text = ('Draft · Only saved' if case.status == 'draft' else
        'Case closed' if case.status == 'closed' else
        'Court ready - your lawyer will explain the next steps' if case.status == 'court_ready' else
        'Evidence verified by your lawyer' if case.status == 'evidence_verified' else
        'Saved · Sharing paused' if not case.lawyer_sharing_allowed else
        'Reviewed by your lawyer' if reviewed else
        'Assigned to ' + (name or 'your lawyer') if advisor else
        'Received by the organization · Awaiting a lawyer')
    at, text = max(reversed(events), key=lambda event: event[0])
    snapshot = CaseSnapshot(case_snapshot=None, summary_status="not_ready")
    if case.status != "draft":
        consent = await db.get(CaseConsent, case.submission_consent_id) if case.submission_consent_id else None
        job = await db.scalar(select(TriageJob).where(TriageJob.case_id == case.id)
            .order_by(TriageJob.date_added.desc(), TriageJob.id.desc()).limit(1)) if consent else None
        stale = await story_changed_since_job(db, case.id, job) if job else False
        assessment = await db.get(CaseAssessment, job.assessment_id) if job and job.assessment_id and not stale else None
        result = current_assessment_result(case, job, assessment, stale=stale)
        narrative = case_narrative(case, consent, job, assessment, result, stale=stale)
        snapshot = CaseSnapshot(case_snapshot=narrative.case_snapshot, summary_status=narrative.summary_status)
    return {"alias": survivor_display_name(case, user.survivor_alias), "status": case.status, "status_text": status_text, "lawyer_reviewed": bool(reviewed), "action_needed": case.action_needed, "latest_update": {"text": text, "at": at.isoformat()}, "submitted_at": case.submitted_at, "advisor": {"name": name or "Assigned lawyer", "average_reply_minutes": average_reply_minutes} if advisor and case.lawyer_sharing_allowed else None, **snapshot.model_dump()}

@router.get("/{case_id}/files/{asset_id}", summary="Download a file attached to my case",
    description="Rechecks case ownership and attachment membership on every request. Includes testimony, evidence, "
        "and CaseDocument files only; internal preparation drafts are excluded. Returns an attachment with no-store headers.")
async def case_file(case_id: UUID, asset_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await owned_case(db, user, case_id)
    return await download_case_asset(db, user, case, asset_id)


async def download_case_asset(db, user, case, asset_id):
    asset = next((item.media for item in [*case.testimonies, *case.evidences, *case.documents]
        if item.media is not None and item.media.id == asset_id), None)
    if asset is None:
        raise HTTPException(404, "File was not found in this case.")
    if asset.size_bytes and asset.size_bytes > 25_000_000:
        raise HTTPException(413, "This file is too large to download here.")
    result = await get_storage_service().download(asset.storage_key, bucket=asset.bucket)
    if not result.success or result.content is None:
        raise HTTPException(503, "This file could not be loaded. Please retry.")
    if len(result.content) > 25_000_000:
        raise HTTPException(413, "This file is too large to download here.")
    await log_audit_event(db, action=AuditAction.RETRIEVE, resource_type="asset", resource_id=asset.id,
        actor_id=user.id, actor_email=user.email, description="Survivor case file downloaded", details={"case_id": str(case.id)})
    await db.commit()
    return Response(content=result.content, media_type=asset.mime_type or "application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(asset.original_filename, safe=""),
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
