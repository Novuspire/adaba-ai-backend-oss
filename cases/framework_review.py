"""Role-scoped, append-only human assessment records; no external AI calls."""
import hashlib
import json
from datetime import timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from cases.assessment_framework import FrameworkInput, POLICY, calculate
from cases.models.framework import FrameworkReview
from cases.models.story import StoryRevision
from cases.models.timeline import TimelineRevision
from cases.models.triage import CaseAssessment
from cases.review import review_case
from includes.utils.database import get_db
from system.models.audit import AuditAction
from system.services.audit import log_audit_event
from users.dependencies import get_current_user
from users.models.users import User

router=APIRouter(prefix='/review/cases',tags=['Evidence completeness and survivor risk'])

class SaveFramework(FrameworkInput):
    request_id: UUID
    expected_version: int = Field(ge=0)
    expected_snapshot: str = Field(pattern=r'^[a-f0-9]{64}$')

async def snapshot(db,case):
    story=await db.scalar(select(StoryRevision).where(StoryRevision.case_id==case.id,StoryRevision.confirmed.is_(True),StoryRevision.kind!='legacy_original').order_by(StoryRevision.version.desc()).limit(1))
    timeline=await db.scalar(select(TimelineRevision).where(TimelineRevision.case_id==case.id,TimelineRevision.status!='private_draft').order_by(TimelineRevision.version.desc()).limit(1))
    assessment=await db.scalar(select(CaseAssessment).where(CaseAssessment.case_id==case.id).order_by(CaseAssessment.date_added.desc(),CaseAssessment.id.desc()).limit(1))
    value={'context':case.assessment_context,'assignment':case.assignment_revision,'intake_version':case.intake_version,
        'testimonies':sorted([dict(id=str(t.id),text=t.text,context=t.additional_context) for t in case.testimonies],key=lambda t:t['id']),
        'story':dict(version=story.version,text=story.text) if story else None,
        'timeline':dict(version=timeline.version,events=timeline.events) if timeline else None,
        'assessment':str(assessment.id) if assessment else None,
        'evidence':sorted([dict(id=str(e.id),context=e.context,link=e.link,status=e.status,checksum=e.media.checksum if e.media else None,filename=e.media.original_filename if e.media else None) for e in case.evidences],key=lambda e:e['id'])}
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()

async def latest(db,case_id):
    return await db.scalar(select(FrameworkReview).where(FrameworkReview.case_id==case_id).order_by(FrameworkReview.version.desc()).limit(1))

async def present(db,case):
    digest=await snapshot(db,case)
    row=await latest(db,case.id)
    record=None
    if row:
        recorded_at=row.date_added if row.date_added.tzinfo else row.date_added.replace(tzinfo=timezone.utc)
        record=dict(id=str(row.id),version=row.version,reviewer_id=str(row.reviewer_id) if row.reviewer_id else None,at=recorded_at,
            findings=row.findings,result=row.result,stale=row.snapshot_digest!=digest,
            review_target_at=recorded_at+timedelta(hours=row.result['risk']['review_target_hours']))
    return dict(policy=POLICY,snapshot_digest=digest,version=row.version if row else 0,review=record,can_edit=case.status!='closed',
        legal_readiness={'status':case.status,'label':'Human-marked court ready' if case.status=='court_ready' else 'Closed' if case.status=='closed' else 'Awaiting legal review / preparation','source':'Existing human-controlled case workflow; not derived from ECS.'},
        inventory={'evidence_count':len(case.evidences),'files_with_checksum':sum(bool(e.media and e.media.checksum) for e in case.evidences),
            'accepted_items':sum(e.status=='accepted' for e in case.evidences),'attachment_analysis':'Not automatically analysed for this assessment.'})

@router.get('/{case_id}/framework-assessment',summary='Read separate completeness and safeguarding assessments',description='Current same-organization staff and assigned lawyer with sharing access only. Approved internal policy, unknown coverage, current workflow readiness and stale snapshot detection. Not externally validated. No survivor credibility score.')
async def read_framework(case_id:UUID,response:Response,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    case=await review_case(db,user,case_id)
    response.headers['Cache-Control']='private, no-store'
    return await present(db,case)

@router.post('/{case_id}/framework-assessment',summary='Save a justified reviewer-assisted completeness and risk assessment',description='Append-only, version-checked assessment under the approved internal policy. Urgent flags bypass weighted thresholds. Never marks court ready or automatically contacts/refers the survivor. Requires a safe-contact safeguarding workflow; not an externally validated risk instrument.')
async def save_framework(case_id:UUID,payload:SaveFramework,response:Response,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    case=await review_case(db,user,case_id)
    response.headers['Cache-Control']='private, no-store'
    findings=FrameworkInput.model_validate(payload.model_dump(include=set(FrameworkInput.model_fields)))
    existing=await db.get(FrameworkReview,payload.request_id)
    if existing:
        if existing.case_id!=case.id or existing.reviewer_id!=user.id or existing.findings!=findings.model_dump(mode='json'):
            raise HTTPException(409,'This assessment request ID was already used.')
        return await present(db,case)
    if case.status=='closed':raise HTTPException(409,'Closed cases are read-only.')
    current=await latest(db,case.id)
    digest=await snapshot(db,case)
    if payload.expected_version!=(current.version if current else 0) or payload.expected_snapshot!=digest:
        raise HTTPException(409,'The case or assessment changed. Reload before saving; your draft has not been submitted.')
    if findings.evidence['digital'].rating and not case.evidences:
        raise HTTPException(422,'No evidence is supplied. Record digital evidence as absent or unknown.')
    if findings.evidence['legal'].rating and (case.assessment_context or {}).get('jurisdiction_status')!='confirmed':
        raise HTTPException(422,'Clarify the applicable jurisdiction before rating legal relevance positively.')
    result=calculate(findings)
    db.add(FrameworkReview(id=payload.request_id,case_id=case.id,reviewer_id=user.id,version=payload.expected_version+1,
        policy_version=POLICY['version'],snapshot_digest=digest,findings=findings.model_dump(mode='json'),result=result))
    if result['risk']['level']=='High':case.priority='High'
    try:
        await log_audit_event(db,action=AuditAction.UPDATE,resource_type='case',resource_id=case.id,actor_id=user.id,actor_email=user.email,
            description='Completeness and safeguarding assessment recorded',details={'review_id':str(payload.request_id),'policy_version':POLICY['version'],'risk_level':result['risk']['level'],'evidence_score':result['evidence']['score']})
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409,'Another reviewer saved first. Reload before saving.') from None
    return await present(db,case)
