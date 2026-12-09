"""Explicit human case-stage changes; attention is independent of lifecycle stage."""
import hashlib
import json
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from cases.models.cases import CaseStatus
from cases.models.triage import LawyerAssignmentReview
from cases.review import review_case
from includes.utils.database import get_db
from system.models.audit import AuditLog, AuditAction
from system.services.audit import log_audit_event
from users.authorization import has_role
from users.dependencies import get_current_user
from users.models.users import User

router = APIRouter(prefix='/review/cases', tags=['Case progress'])
LABELS = {'under_review': 'Under review', 'lawyer_assigned': 'Lawyer assigned',
          'evidence_verified': 'Evidence verified', 'court_ready': 'Court ready', 'closed': 'Closed'}


def available(case, user):
    if case.status == 'closed':
        return ['reopen'] if has_role(user, 'organisation') else []
    actions = ['return_to_review', 'close'] if case.status == 'court_ready' else ['close']
    if case.status == 'submitted': actions.insert(0, 'start_review')
    if case.status != 'court_ready': actions += ['clear_attention' if case.action_needed else 'request_information']
    if case.status == 'evidence_verified': actions.insert(0, 'mark_court_ready')
    return actions


def present(case, user):
    at = case.last_updated
    if at.tzinfo is None: at = at.replace(tzinfo=timezone.utc)
    return {'status': case.status, 'action_needed': case.action_needed,
            'updated_at': at.isoformat(), 'actions': available(case, user)}


@router.get('/{case_id}/progress', summary='Read permitted human case-progress actions')
async def progress(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await review_case(db, user, case_id)
    response.headers['Cache-Control'] = 'private, no-store'
    return present(case, user)


class ProgressChange(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    request_id: UUID
    action: Literal['start_review', 'request_information', 'clear_attention', 'mark_court_ready', 'close', 'reopen', 'return_to_review']
    expected_updated_at: datetime
    note: str = Field(min_length=5, max_length=2000)
    documents_reviewed: bool = False


@router.post('/{case_id}/progress', summary='Save an audited human case-progress decision',
    description='Same-organization staff or the current assigned lawyer only. Survivor-visible notes are required. '
    'Court readiness requires evidence verification, a current assignment review and explicit document-review confirmation. '
    'It does not mean filed, sworn, court-approved or legally successful. Only organization staff may reopen a closed case.')
async def change_progress(case_id: UUID, payload: ProgressChange, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await review_case(db, user, case_id)
    response.headers['Cache-Control'] = 'private, no-store'
    digest = hashlib.sha256(json.dumps(payload.model_dump(mode='json'), sort_keys=True).encode()).hexdigest()
    existing = await db.scalar(select(AuditLog).where(AuditLog.details['progress_request_id'].as_string() == str(payload.request_id)))
    if existing:
        if existing.resource_id != str(case.id) or existing.actor_id != user.id or existing.details.get('request_digest') != digest:
            raise HTTPException(409, 'This request reference belongs to a different change.')
        return present(case, user)
    actual = case.last_updated
    if actual.tzinfo is None: actual = actual.replace(tzinfo=timezone.utc)
    if payload.expected_updated_at.tzinfo is None or actual != payload.expected_updated_at:
        raise HTTPException(409, 'The case changed. Refresh before saving your decision.')
    if payload.action not in available(case, user):
        raise HTTPException(409, 'This action is not available in the current case state.')
    before, attention_before = case.status, case.action_needed
    if payload.action == 'start_review': case.status = CaseStatus.UNDER_REVIEW
    elif payload.action == 'request_information': case.action_needed = True
    elif payload.action == 'clear_attention': case.action_needed = False
    elif payload.action == 'mark_court_ready':
        if case.action_needed or not case.evidences or any(e.status != 'accepted' for e in case.evidences):
            raise HTTPException(409, 'Resolve information requests and verify all current evidence first.')
        reviewed = await db.scalar(select(LawyerAssignmentReview.id).where(
            LawyerAssignmentReview.case_id == case.id,
            LawyerAssignmentReview.reviewer_id == case.assigned_lawyer_id,
            LawyerAssignmentReview.assignment_revision == case.assignment_revision,
            LawyerAssignmentReview.case_hash_key == (case.case_hash or '')))
        if not reviewed or not case.lawyer_sharing_allowed or not payload.documents_reviewed:
            raise HTTPException(409, 'The assigned lawyer must review the current case, and you must confirm the required documents have been reviewed.')
        case.status = CaseStatus.COURT_READY
    elif payload.action == 'return_to_review': case.status = CaseStatus.LAWYER_ASSIGNED
    elif payload.action == 'close':
        case.status, case.action_needed = CaseStatus.CLOSED, False
    elif payload.action == 'reopen':
        case.status = CaseStatus.LAWYER_ASSIGNED if case.assigned_lawyer_id and case.lawyer_sharing_allowed else CaseStatus.UNDER_REVIEW
        case.action_needed = False
    now = datetime.now(timezone.utc)
    label = 'Your legal team needs more information.' if payload.action == 'request_information' else 'Your legal team reviewed the information request.' if payload.action == 'clear_attention' else f'Case status: {LABELS[case.status]}.'
    logs = list(case.audit_logs or [])
    logs.append({'action': 'case_progress_updated', 'timestamp': now.isoformat(), 'public_message': f'{label} {payload.note}'})
    case.audit_logs, case.last_updated = logs, now
    await log_audit_event(db, action=AuditAction.UPDATE, resource_type='case', resource_id=case.id,
        actor_id=user.id, actor_email=user.email, description='Case progress updated', details={
            'progress_request_id': str(payload.request_id), 'request_digest': digest, 'action': payload.action,
            'before': before, 'after': case.status, 'attention_before': attention_before,
            'attention_after': case.action_needed, 'survivor_visible_note': payload.note})
    from mailer.service import enqueue, wake
    await enqueue(db, case, case.user_id, 'status', f'progress:{payload.request_id}')
    await db.commit()
    await wake()
    return present(case, user)
