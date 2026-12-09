"""Survivor-owned story versions, confirmation and private work in progress.

No provider calls: sharing a revision updates the case for staff review and marks
older generated documents stale. Staff explicitly request regeneration.
"""
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from cases.access import require_case_access
from cases.models.cases import CaseStatus, Testimony
from cases.models.story import StoryRevision
from cases.reports import load_report
from includes.utils.database import get_db
from users.dependencies import get_current_user
from triage.queue import utcnow

router = APIRouter(prefix='/cases', tags=['Survivor story revisions'])

class StoryUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    expected_version: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=30000)
    kind: Literal['addition', 'correction'] = 'addition'
    confirm: bool = False

def primary_testimony(case):
    return min(case.testimonies, key=lambda item: (item.date_added, str(item.id))) if case.testimonies else None

async def story_revisions(db, case_id):
    return list((await db.scalars(select(StoryRevision).where(StoryRevision.case_id == case_id)
        .order_by(StoryRevision.version.desc()))).all())

async def record_story(db, case, text, confirmed, kind='original', recorded_at=None, recorded_timezone=None):
    rows = await story_revisions(db, case.id)
    # Before updating legacy testimony, preserve its exact original words.
    primary = primary_testimony(case)
    if not rows and primary and primary.text and primary.text != text:
        db.add(StoryRevision(case_id=case.id, author_id=case.user_id, version=1,
            text=primary.text, confirmed=case.status != CaseStatus.DRAFT, kind='legacy_original'))
        version = 2
    else:
        version = rows[0].version + 1 if rows else 1
    db.add(StoryRevision(case_id=case.id, author_id=case.user_id, version=version,
        text=text, confirmed=confirmed, kind=kind, recorded_at=recorded_at, recorded_timezone=recorded_timezone))
    await db.flush()
    return version

async def view_story(db, case, owner):
    rows = await story_revisions(db, case.id)
    visible = rows if owner else [row for row in rows if row.confirmed]
    primary = primary_testimony(case)
    return dict(version=rows[0].version if owner and rows else (visible[0].version if visible else 0),
        can_edit=owner and case.status != CaseStatus.CLOSED,
        current_text=primary.text or '' if primary else '',
        pending_text=rows[0].text if owner and rows and not rows[0].confirmed else None,
        confirmed=bool(visible and visible[0].confirmed),
        history=[dict(version=row.version, text=row.text, kind=row.kind,
            confirmed=row.confirmed, saved_at=row.date_added) for row in visible])

@router.get('/{case_id}/story', summary='Read my story or its confirmed history',
    description='Unfinished revisions are visible only to the case owner. Same-organization staff and the currently assigned lawyer receive confirmed versions only. No model provider is called.')
async def get_story(case_id: UUID, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    case = await require_case_access(db, user, case_id)
    case = await load_report(db, case.id)
    response.headers['Cache-Control'] = 'private, no-store'
    return await view_story(db, case, case.user_id == user.id)

@router.put('/{case_id}/story', summary='Save a private story draft or confirm and share an update',
    description='Owner only, append-only version history with optimistic concurrency. Full story snapshots preserve earlier words. Confirmed changes update the testimony, notify through case activity, and invalidate older generated documents. This does not submit draft cases or call AI providers.')
async def save_story(case_id: UUID, payload: StoryUpdate, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    case = await load_report(db, case_id)
    if not case or case.user_id != user.id:
        raise HTTPException(404, 'Case was not found.')
    if case.status == CaseStatus.CLOSED:
        raise HTTPException(409, 'This case is closed. Contact the organization to reopen it.')
    if '\x00' in payload.text:
        raise HTTPException(422, 'Remove unsupported characters from the story.')
    current = await story_revisions(db, case.id)
    if payload.expected_version != (current[0].version if current else 0):
        raise HTTPException(409, 'Your story changed in another window. Reload before saving; keep a copy of your edits.')
    # Preserve original testimony even when the first operation is a private draft.
    try:
        await record_story(db, case, payload.text, payload.confirm, payload.kind)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, 'Your story changed. Reload before saving.') from None
    if payload.confirm:
        primary = primary_testimony(case)
        if primary:
            primary.text = payload.text
            primary.additional_context = {**(primary.additional_context or {}), "story_confirmed": True}
        else:
            case.testimonies.append(Testimony(user_id=user.id, text=payload.text))
        from sqlalchemy import update
        from cases.models.lawyer_workspace import TestimonyReview
        from cases.utils import compute_case_hash
        case.case_hash = compute_case_hash(case)
        if case.status == 'court_ready': case.status = 'lawyer_assigned'
        case.last_updated = utcnow()
        from system.models.audit import AuditAction
        from system.services.audit import log_audit_event
        await log_audit_event(db, action=AuditAction.UPDATE, resource_type='case', resource_id=case.id,
            actor_id=user.id, actor_email=user.email, description='Survivor confirmed a story update',
            details={'kind': payload.kind})
        # A previous lawyer review cannot approve words added afterwards.
        await db.execute(update(TestimonyReview).where(TestimonyReview.case_id == case.id).values(
            reviewed_at=None, version=TestimonyReview.version + 1))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, 'Your story changed. Reload before saving.') from None
    response.headers['Cache-Control'] = 'private, no-store'
    return await view_story(db, case, True)

async def story_changed_since_job(db, case_id, job):
    latest = await db.scalar(select(StoryRevision).where(StoryRevision.case_id == case_id,
        StoryRevision.confirmed.is_(True), StoryRevision.kind != 'legacy_original').order_by(StoryRevision.version.desc()).limit(1))
    from cases.models.timeline import TimelineRevision
    timeline = await db.scalar(select(TimelineRevision).where(TimelineRevision.case_id == case_id,
        TimelineRevision.status != 'private_draft').order_by(TimelineRevision.version.desc()).limit(1))
    return bool((latest and (job.snapshot or {}).get('story_version', 0) != latest.version)
        or (timeline and (job.snapshot or {}).get('timeline_version', 0) != timeline.version))


def current_inputs_predicate():
    """SQL predicate shared by lawyer queue counts and readiness indicators."""
    from sqlalchemy import and_, func
    from cases.models.cases import Case
    from cases.models.timeline import TimelineRevision
    from triage.models import TriageJob
    story = select(func.max(StoryRevision.version)).where(StoryRevision.case_id == Case.id,
        StoryRevision.confirmed.is_(True), StoryRevision.kind != 'legacy_original').correlate(Case).scalar_subquery()
    timeline = select(func.max(TimelineRevision.version)).where(TimelineRevision.case_id == Case.id,
        TimelineRevision.status != 'private_draft').correlate(Case).scalar_subquery()
    def snapshot_version(field):
        return select(TriageJob.snapshot[field].as_integer()).where(TriageJob.case_id == Case.id).order_by(
            TriageJob.date_added.desc(), TriageJob.id.desc()).limit(1).correlate(Case).scalar_subquery()
    return and_(func.coalesce(story, 0) == func.coalesce(snapshot_version('story_version'), 0),
        func.coalesce(timeline, 0) == func.coalesce(snapshot_version('timeline_version'), 0))
