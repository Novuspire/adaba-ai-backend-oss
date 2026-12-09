"""Shared factual chronology; no legal conclusions, private notes or provider calls."""
from typing import Literal
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from cases.consent import latest_consent, processing_allowed
from cases.access import require_case_access
from cases.models.cases import Case
from cases.models.timeline import TimelineRevision
from cases.models.triage import CaseAssessment
from cases.draft_quality import narrative_is_clean
from includes.utils.database import get_db
from triage.models import TriageJob
from users.dependencies import get_current_user
from users.models.users import User

router = APIRouter(prefix='/cases', tags=['Case timeline'])

class EventInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    id: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=4000)
    title: str | None = Field(default=None, max_length=200)
    time: str | None = Field(default=None, max_length=100)
    location: str | None = Field(default=None, max_length=200)
    evidence_ids: list[UUID] = Field(default_factory=list, max_length=30)
    reported_time: str | None = Field(default=None, max_length=200)
    order_uncertain: bool = False
    source: Literal['ai_suggestion', 'survivor'] = 'survivor'
    source_excerpt: str | None = Field(default=None, max_length=4000)
    recorded_at: datetime | None = None
    time_zone: str | None = Field(default=None, max_length=80)
    time_anchor: str | None = Field(default=None, max_length=10)
    time_precision: Literal['day','month','year','range','unknown'] = 'unknown'
    date_start: str | None = Field(default=None, max_length=10)
    date_end: str | None = Field(default=None, max_length=10)

class IncidentDraft(BaseModel):
    model_config = ConfigDict(extra='forbid')
    approximateDate: str = Field(default='', max_length=200)
    time: str = Field(default='', max_length=100)
    platform: str = Field(default='', max_length=200)
    title: str = Field(default='', max_length=200)
    description: str = Field(default='', max_length=4000)
    existingEvidence: str = Field(default='', max_length=100)
    attachments: list[str] = Field(default_factory=list, max_length=30)

class TimelineEditorState(BaseModel):
    model_config = ConfigDict(extra='forbid')
    deferred: bool | None = None
    incident: IncidentDraft = Field(default_factory=IncidentDraft)
    responses: dict[str, str] = Field(default_factory=dict, max_length=100)

    @model_validator(mode='after')
    def bounded_responses(self):
        if any(len(key)>100 or len(value)>1000 for key,value in self.responses.items()):
            raise ValueError('Response drafts are too long.')
        return self

class TimelineUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    editor_state: TimelineEditorState | None = None
    expected_version: int = Field(ge=0)
    expected_story_version: int | None = Field(default=None, ge=0)
    assessment_id: UUID | None = None
    status: Literal['private_draft', 'survivor_edited', 'survivor_confirmed']
    events: list[EventInput] = Field(max_length=100)

    @model_validator(mode='after')
    def unique_ids(self):
        if len({event.id for event in self.events}) != len(self.events):
            raise ValueError('Event IDs must be unique')
        return self

async def timeline_view(db, case, include_private=False):
    revision_query = select(TimelineRevision).where(TimelineRevision.case_id == case.id)
    if not include_private:
        revision_query = revision_query.where(TimelineRevision.status != 'private_draft')
    revision = await db.scalar(revision_query
        .order_by(TimelineRevision.version.desc()).limit(1))
    job = await db.scalar(select(TriageJob).where(TriageJob.case_id == case.id)
        .order_by(TriageJob.date_added.desc(), TriageJob.id.desc()).limit(1))
    record = await db.get(CaseAssessment, job.assessment_id) if job and job.status == 'complete' and job.assessment_id else None
    if record and (record.consent_id != case.submission_consent_id or (case.assessment_context and record.context != case.assessment_context) or not narrative_is_clean(record.result)):
        record = None
    from cases.models.story import StoryRevision
    from datetime import timezone
    story = await db.scalar(select(StoryRevision).where(StoryRevision.case_id == case.id,
        StoryRevision.confirmed.is_(True), StoryRevision.kind != 'legacy_original').order_by(StoryRevision.version.desc()).limit(1))
    def aware(value): return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    needs_review = bool(revision and story and aware(story.date_added) > aware(revision.date_added))
    if record and job:
        from cases.story import story_changed_since_job
        if await story_changed_since_job(db, case.id, job): record = None
    if revision:
        return dict(editor_state=revision.editor_state if include_private else {}, story_version=story.version if story else 0, needs_review=needs_review, version=revision.version, status=revision.status, assessment_id=revision.assessment_id,
            events=revision.events, newer_ai_draft=bool(record and record.id != revision.assessment_id),
            ordering_confidence='human_reviewed' if revision.status == 'survivor_confirmed' and not needs_review and not any(e.get('order_uncertain') for e in revision.events) else 'uncertain',
            ordering_reason='Check dates and sequence against your updated story.' if needs_review else 'Order confirmed as remembered; uncertain dates or positions remain uncertain.' if revision.status == 'survivor_confirmed' else 'The survivor has edited this chronology; its order still needs confirmation.')
    events = []
    if record:
        # Explicit allowlist: never serialize the rest of the internal assessment.
        events = [dict(id=f'{record.id}:{i}', text=item['text'], reported_time=item.get('reported_time'))
            for i, item in enumerate(record.result.get('timeline', []))]
    return dict(story_version=story.version if story else 0, version=0, status='ai_draft' if events else 'not_ready', assessment_id=record.id if record else None,
        events=events, newer_ai_draft=False, ordering_confidence=record.result.get('timeline_ordering', 'uncertain') if record else 'uncertain',
        ordering_reason='AI estimate of sequence only, not credibility or a calibrated probability. Please check dates and order.')

@router.get('/{case_id}/timeline', summary='Read the shared factual chronology',
    description='Owner, same-organization staff or currently assigned lawyer with sharing consent only. Returns factual events only, never internal assessments. Survivor revisions supersede AI drafts and are never overwritten by reprocessing.')
async def get_timeline(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await require_case_access(db, user, case_id)
    response.headers['Cache-Control'] = 'private, no-store'
    owner = case.user_id == user.id
    can_edit = owner and case.status != 'closed'
    consent = await latest_consent(db, user.id, case.id) if owner and case.status == 'draft' else None
    return {**await timeline_view(db, case, owner), 'can_edit': can_edit,
        'ai_timeline_allowed': processing_allowed(consent, "aiTimelineProcessing", case_id=case.id)}

@router.put('/{case_id}/timeline', summary='Correct or confirm my chronology',
    description='Owner-only append-only revision. Expected version and assessment ID prevent stale writes. Original testimony and AI assessment remain unchanged. Confirmation does not verify facts or approve legal conclusions.')
async def save_timeline(case_id: UUID, payload: TimelineUpdate, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await db.scalar(select(Case).where(Case.id == case_id, Case.user_id == user.id).with_for_update())
    if case is None:
        raise HTTPException(404, 'Case was not found.')
    if case.status == 'closed':
        raise HTTPException(409, 'This case is closed.')
    current = await timeline_view(db, case, True)
    if payload.expected_story_version is not None and payload.expected_story_version != current.get('story_version',0):
        raise HTTPException(409,'Your story changed. Refresh the timeline before saving these events.')
    if payload.expected_version != current['version'] or payload.assessment_id != current['assessment_id']:
        raise HTTPException(409, 'The timeline changed. Reload it before saving your corrections.')
    if payload.status == 'survivor_confirmed' and not payload.events:
        raise HTTPException(422, 'Add at least one event before confirming.')
    if payload.status != 'private_draft' and case.status != 'draft':
        if case.status == 'court_ready': case.status = 'lawyer_assigned'
        from triage.queue import utcnow
        case.last_updated = utcnow()
    from cases.models.cases import CaseEvidence
    evidence_ids = {id for event in payload.events for id in event.evidence_ids}
    if evidence_ids:
        existing = set((await db.scalars(select(CaseEvidence.id).where(CaseEvidence.case_id==case.id, CaseEvidence.id.in_(evidence_ids)))).all())
        if existing != evidence_ids:
            raise HTTPException(422, 'Linked evidence must belong to this case.')
    # Server-owned reference dates survive later reviews and unrelated edits.
    # A newly entered relative phrase refers to when that change is recorded.
    from cases.story import story_revisions
    from cases.models.cases import Testimony
    from cases.timeline_privacy import date_window
    revisions = await story_revisions(db, case.id)
    primary = await db.scalar(select(Testimony).where(Testimony.case_id==case.id).order_by(Testimony.date_added,Testimony.id).limit(1))
    previous = {event['id']: event for event in current['events']}
    saved_events=[]
    now=datetime.now(timezone.utc)
    for event in payload.events:
        value=event.model_dump(mode='json')
        old=previous.get(event.id)
        if old and old.get('reported_time') == event.reported_time and old.get('time_anchor'):
            for key in ('time_anchor','recorded_at','time_zone'):
                value[key]=old.get(key)
        else:
            recorded=now
            # New extracted events anchor to their first appearance in the story,
            # never to a date supplied by the client or today's review date.
            if not old and event.source_excerpt and event.reported_time and event.reported_time.casefold() in event.source_excerpt.casefold():
                match=next((row for row in reversed(revisions) if event.source_excerpt in row.text),None)
                if match: recorded=match.date_added
                elif primary and event.source_excerpt in (primary.text or ''): recorded=primary.date_added
            if recorded.tzinfo is None: recorded=recorded.replace(tzinfo=timezone.utc)
            zone_name=event.time_zone or 'UTC'
            try: zone=ZoneInfo(zone_name)
            except ZoneInfoNotFoundError: raise HTTPException(422,'Choose a valid timeline timezone.') from None
            value.update(recorded_at=recorded.isoformat(),time_zone=zone_name,time_anchor=recorded.astimezone(zone).date().isoformat())
        window=date_window(event.reported_time,datetime.fromisoformat(value['time_anchor']).date())
        value.update(time_precision=window['precision'],date_start=window['start'],date_end=window['end'])
        saved_events.append(value)
    editor=dict(current.get('editor_state') or {})
    if payload.editor_state: editor.update(payload.editor_state.model_dump(exclude_unset=True))
    if payload.status == 'survivor_confirmed': editor['deferred']=False
    db.add(TimelineRevision(case_id=case.id, author_id=user.id, version=current['version'] + 1,
        assessment_id=payload.assessment_id, status=payload.status,
        events=saved_events, editor_state=editor))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, 'The timeline changed. Reload it before saving your corrections.') from None
    response.headers['Cache-Control'] = 'private, no-store'
    return {**await timeline_view(db, case, True), 'can_edit': True}


@router.get('/tasks/pending', summary='List my deferred report tasks', description='Owner-only reminders. Latest persisted timeline revision controls pending/completed state. Closed cases are excluded; private drafts are never disclosed to staff or lawyers.')
async def pending_tasks(response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    latest=(select(TimelineRevision.case_id,func.max(TimelineRevision.version).label('version'))
        .join(Case,Case.id==TimelineRevision.case_id).where(Case.user_id==user.id,Case.status!='closed')
        .group_by(TimelineRevision.case_id).subquery())
    rows=(await db.execute(select(Case,TimelineRevision).join(TimelineRevision,TimelineRevision.case_id==Case.id)
        .join(latest,(latest.c.case_id==Case.id)&(latest.c.version==TimelineRevision.version))
        .where(Case.user_id==user.id,Case.status!='closed')
        .order_by(TimelineRevision.date_added.desc(),TimelineRevision.version.desc()))).all()
    seen=set(); tasks=[]
    for case,revision in rows:
        if case.id in seen: continue
        seen.add(case.id)
        if (revision.editor_state or {}).get('deferred') and revision.status!='survivor_confirmed':
            tasks.append(dict(id=f'{case.id}:timeline',case_id=str(case.id),case_no=case.case_no,kind='timeline',label='Review your timeline',deferred_at=revision.date_added,case_status=case.status))
    response.headers['Cache-Control']='private, no-store'
    return tasks
