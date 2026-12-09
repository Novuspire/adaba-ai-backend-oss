"""Designed review actions with assignment checks and genuinely private notes."""
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from cases.access import require_case_access
from cases.review import review_case
from cases.models.cases import Case, CaseEvidence, CaseStatus
from cases.models.lawyer_workspace import EvidenceReview, TestimonyReview
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.models.users import User
from users.authorization import has_role, is_developer
from messaging.routers.case_messages import send as send_message, SendCaseMessage, read_thread

router=APIRouter(tags=['Lawyer review workspace'])

async def assigned(db,user,case_id):
    case=await review_case(db,user,case_id)
    if not has_role(user,'lawyer') or not (case.assigned_lawyer_id==user.id or is_developer(user)):
        raise HTTPException(404,'Case was not found.')
    return case

@router.get('/legal/cases/{case_id}/testimony-workspace',summary='Read testimony review and my private notes',description='Current assigned lawyer only. Private notes are scoped to their author and are never returned through survivor or organization endpoints.')
async def testimony_workspace(case_id:UUID,response:Response,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    case=await assigned(db,user,case_id)
    review=await db.scalar(select(TestimonyReview).where(TestimonyReview.case_id==case.id,TestimonyReview.reviewer_id==user.id))
    thread=await read_thread(case_id,response,None,db,user)
    from cases.models.transcription import TranscriptionJob
    recordings = (await db.scalars(select(TranscriptionJob).where(
        TranscriptionJob.case_id == case.id, TranscriptionJob.user_id == case.user_id
    ).order_by(TranscriptionJob.recording_id, TranscriptionJob.chunk_index))).all()
    response.headers['Cache-Control']='private, no-store'
    return {'version':review.version if review else 0,'private_notes':review.private_notes if review else '',
        'reviewed_at':review.reviewed_at if review else None,'saved_at':review.last_updated if review else None,
        'testimonies':[{'id':str(t.id),'text':t.text,'submitted_at':t.date_added,'media':{'id':str(t.media.id),'filename':t.media.original_filename,'mime':t.media.mime_type} if t.media else None} for t in case.testimonies],
        'recordings':[{'id':str(job.id), 'recording_id':str(job.recording_id), 'index':job.chunk_index,
            'created_at':job.date_added} for job in recordings],
        'clarifications':thread['messages'],'assignment_token':thread['assignment_token'],'can_send':thread['can_send']}


@router.get('/legal/cases/{case_id}/recordings/{job_id}/audio', summary='Listen to an assigned case recording section',
    description='Rechecks current assignment, organization, survivor sharing and recording ownership on every request. Includes saved original transcription audio, even when it is not a testimony attachment. No public storage URLs.')
async def recording_audio(case_id:UUID, job_id:UUID, db:AsyncSession=Depends(get_db), user:User=Depends(get_current_user)):
    case = await assigned(db, user, case_id)
    from cases.models.transcription import TranscriptionJob
    from includes.services import get_storage_service
    job = await db.scalar(select(TranscriptionJob).where(TranscriptionJob.id == job_id,
        TranscriptionJob.case_id == case.id, TranscriptionJob.user_id == case.user_id))
    if job is None:
        raise HTTPException(404, 'Recording was not found in this case.')
    result = await get_storage_service().download(job.storage_key, bucket=job.bucket)
    if not result.success or result.content is None:
        raise HTTPException(503, 'The recording could not be loaded. Please retry.')
    if len(result.content) > 4 * 1024 * 1024:
        raise HTTPException(413, 'This recording section is too large to load here.')
    from system.models.audit import AuditAction
    from system.services.audit import log_audit_event
    await log_audit_event(db, action=AuditAction.RETRIEVE, resource_type='case', resource_id=case.id,
        actor_id=user.id, actor_email=user.email, description='Case recording section opened', details={'recording_section_id':str(job.id)})
    await db.commit()
    return Response(content=result.content, media_type='audio/wav', headers={
        'Cache-Control':'private, no-store', 'X-Content-Type-Options':'nosniff',
        'Content-Disposition':f'attachment; filename="recording-{job.recording_id}-part-{job.chunk_index + 1}.wav"'})

class TestimonyUpdate(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_version:int=Field(ge=0)
    private_notes:str=Field(max_length=500)
    reviewed:bool

@router.put('/legal/cases/{case_id}/testimony-workspace',summary='Save my private notes and testimony review')
async def save_testimony(case_id:UUID,payload:TestimonyUpdate,response:Response,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    case=await assigned(db,user,case_id)
    review=await db.scalar(select(TestimonyReview).where(TestimonyReview.case_id==case.id,TestimonyReview.reviewer_id==user.id))
    if payload.expected_version!=(review.version if review else 0):raise HTTPException(409,'Your notes changed. Reload before saving.')
    if case.status==CaseStatus.CLOSED:raise HTTPException(409,'This case is closed.')
    if not review:
        review=TestimonyReview(case_id=case.id,reviewer_id=user.id,version=0,private_notes='');db.add(review)
    review.version+=1;review.private_notes=payload.private_notes
    review.reviewed_at=review.reviewed_at or datetime.now(timezone.utc) if payload.reviewed else None
    await db.commit()
    return await testimony_workspace(case_id,response,db,user)

@router.get('/cases/{case_id}/evidence-workspace',summary='Read saved evidence and shared context requests')
async def evidence_workspace(case_id:UUID,response:Response,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    case=await require_case_access(db,user,case_id)
    # Load complete attachment membership through the authorized review/owner workspace.
    from cases.survivor_workspace import owned_case
    case=await owned_case(db,user,case_id) if case.user_id==user.id else await review_case(db,user,case_id)
    records=(await db.scalars(select(EvidenceReview).where(EvidenceReview.case_id==case.id).order_by(EvidenceReview.date_added.desc(),EvidenceReview.id.desc()))).all()
    latest={}
    for record in records:latest.setdefault(str(record.evidence_id),record)
    response.headers['Cache-Control']='private, no-store'
    return {'case_no':case.case_no,'case_status':case.status,'can_review':bool(has_role(user,'lawyer') and (case.assigned_lawyer_id==user.id or is_developer(user)) and case.status!=CaseStatus.CLOSED),
        'items':[{'id':str(e.id),'variant':e.variant,'status':e.status,'date_added':e.date_added,'link':e.link,'context':e.context,
            'media':{'id':str(e.media.id),'original_filename':e.media.original_filename,'mime_type':e.media.mime_type} if e.media else None,
            'context_request':{'message':latest[str(e.id)].context_request,'at':latest[str(e.id)].date_added} if str(e.id) in latest and latest[str(e.id)].context_request else None} for e in case.evidences]}

class EvidenceUpdate(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    request_id:UUID
    expected_status:Literal['under_review','accepted','needs_context']
    status:Literal['under_review','accepted','needs_context']
    context_request:str=Field(default='',max_length=3000)
    @model_validator(mode='after')
    def require_context(self):
        if self.status=='needs_context' and not self.context_request:raise ValueError('Describe the context needed.')
        return self

@router.post('/legal/cases/{case_id}/evidence/{evidence_id}/review',summary='Review evidence or request survivor clarification',description='Assigned lawyer only; saves status, immutable review history and sends a case message for context requests. Acceptance records review, not authenticity.')
async def review_evidence(case_id:UUID,evidence_id:UUID,payload:EvidenceUpdate,response:Response,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    await db.scalar(select(Case).where(Case.id==case_id).with_for_update())
    case=await assigned(db,user,case_id)
    if case.status==CaseStatus.CLOSED:raise HTTPException(409,'This case is closed.')
    evidence=next((e for e in case.evidences if e.id==evidence_id),None)
    if not evidence:raise HTTPException(404,'Evidence was not found.')
    existing=await db.get(EvidenceReview,payload.request_id)
    if existing:
        if existing.case_id!=case.id or existing.evidence_id!=evidence.id or existing.reviewer_id!=user.id or existing.status!=payload.status or existing.context_request!=payload.context_request:
            raise HTTPException(409,'This review request was already used.')
        return await evidence_workspace(case_id,response,db,user)
    if evidence.status!=payload.expected_status:raise HTTPException(409,'Evidence review changed. Refresh before saving.')
    evidence.status=payload.status
    if payload.status!='accepted' and case.status in {CaseStatus.EVIDENCE_VERIFIED, CaseStatus.COURT_READY}:
        case.status=CaseStatus.LAWYER_ASSIGNED
    db.add(EvidenceReview(id=payload.request_id,case_id=case.id,evidence_id=evidence.id,reviewer_id=user.id,status=payload.status,context_request=payload.context_request,assignment_revision=case.assignment_revision))
    if payload.status=='needs_context':
        case.action_needed = True
        name=evidence.media.original_filename if evidence.media else evidence.link or str(evidence.id)
        await send_message(case_id,SendCaseMessage(content=f'Evidence clarification requested\nEvidence: {name}\n\n{payload.context_request}',request_id=payload.request_id,assignment_token=f'{case.id}:{case.assigned_lawyer_id}:{case.assignment_revision or "initial"}'),db,user)
    else:await db.commit()
    return await evidence_workspace(case_id,response,db,user)

class EvidenceVerification(BaseModel):
    model_config=ConfigDict(extra='forbid')
    evidence_ids:list[UUID]=Field(min_length=1,max_length=1000)

@router.post('/legal/cases/{case_id}/evidence-verification',summary='Confirm completion of all submitted evidence reviews',description='Assigned lawyer only. All current items must be accepted; stale evidence sets are rejected. Updates the shared case stage, not evidence authenticity or court readiness.')
async def verify_evidence(case_id:UUID,payload:EvidenceVerification,response:Response,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    await db.scalar(select(Case).where(Case.id==case_id).with_for_update())
    case=await assigned(db,user,case_id)
    if case.status not in [CaseStatus.LAWYER_ASSIGNED,CaseStatus.UNDER_REVIEW,CaseStatus.EVIDENCE_VERIFIED]:
        raise HTTPException(409,'This case is not available for evidence verification.')
    if set(payload.evidence_ids)!={item.id for item in case.evidences} or len(payload.evidence_ids)!=len(case.evidences):
        raise HTTPException(409,'The evidence list changed. Reload and review all current items.')
    if not case.evidences or any(item.status!='accepted' for item in case.evidences):
        raise HTTPException(409,'Accept every evidence item and resolve context requests before verifying.')
    records=(await db.scalars(select(EvidenceReview).where(EvidenceReview.case_id==case.id).order_by(EvidenceReview.date_added.desc(),EvidenceReview.id.desc()))).all()
    latest={}
    for record in records:latest.setdefault(record.evidence_id,record)
    if any(item.id not in latest or latest[item.id].reviewer_id!=user.id or latest[item.id].assignment_revision!=case.assignment_revision for item in case.evidences):
        raise HTTPException(409,'Review each item under the current lawyer assignment before verifying.')
    if case.status!=CaseStatus.EVIDENCE_VERIFIED:
        case.status=CaseStatus.EVIDENCE_VERIFIED
        from mailer.service import enqueue
        await enqueue(db, case, case.user_id, 'status', f'verified:{case.id}:{uuid4()}')
        from system.models.audit import AuditAction
        from system.services.audit import log_audit_event
        await log_audit_event(db,action=AuditAction.UPDATE,resource_type='case',resource_id=case.id,actor_id=user.id,actor_email=user.email,description='Lawyer completed evidence verification',details={'evidence_ids':[str(item.id) for item in case.evidences]})
        await db.commit()
    from mailer.service import wake
    await wake()
    return await evidence_workspace(case_id,response,db,user)

@router.get('/review/cases/{case_id}/files/{asset_id}',summary='Open a file from an authorized case',description='Rechecks current organization or lawyer assignment, sharing and file membership on every download. No public storage URLs.')
async def review_file(case_id:UUID,asset_id:UUID,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    from cases.survivor_workspace import download_case_asset
    case=await review_case(db,user,case_id)
    return await download_case_asset(db,user,case,asset_id)
