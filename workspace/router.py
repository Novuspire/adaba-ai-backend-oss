"""Shared dashboard tools. Every query is scoped by the requested, authorized dashboard."""
from datetime import datetime, timezone
from hashlib import sha256
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select, func, String
from sqlalchemy.ext.asyncio import AsyncSession
from cases.models.cases import Case, CaseDocument, CaseEvidence, Testimony
from cases.legal import scope_for as lawyer_scope
from feedback.models.tickets import FeedbackTicket, FeedbackEntry
from messaging.models.conversation import Conversation, ConversationParticipant
from messaging.models.message import Message
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.authorization import has_role, is_developer
from users.models.users import User
from users.identity import survivor_display_name
from workspace.models.preferences import WorkspacePreference

router = APIRouter(prefix='/workspace', tags=['Dashboard tools'])
Dashboard = Literal['survivor', 'lawyer', 'organisation']
DEFAULTS = {'cases': True, 'messages': True, 'feedback': True}


def authorize(user, dashboard):
    if not has_role(user, dashboard): raise HTTPException(403, 'This dashboard is not available to your account.')


def case_scope(user, dashboard):
    authorize(user, dashboard)
    if dashboard == 'survivor': return [Case.user_id == user.id]
    if dashboard == 'lawyer': return lawyer_scope(user)
    return [Case.organization_key == user.organization_key, Case.status != 'draft']


def case_url(dashboard, case_id):
    if dashboard == 'survivor': return f'/survivor/cases/{case_id}'
    return f'/{"legal" if dashboard == "lawyer" else "organisation"}/cases?case={case_id}'


def root(dashboard): return 'legal' if dashboard == 'lawyer' else dashboard


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class SearchItem(BaseModel):
    id: str
    kind: str
    title: str
    detail: str
    href: str


class SearchResult(BaseModel):
    items: list[SearchItem]
    total: int
    offset: int
    limit: int


@router.get('/search', response_model=SearchResult, summary='Search only data visible to this dashboard')
async def search(response: Response, dashboard: Dashboard, q: str = Query(min_length=2, max_length=120),
    offset: int = Query(0, ge=0, le=10000), limit: int = Query(25, ge=1, le=50),
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    scope = case_scope(user, dashboard); response.headers['Cache-Control'] = 'private, no-store'
    q = q.strip()
    if len(q) < 2: raise HTTPException(422, 'Enter at least two characters.')
    def match(column): return column.icontains(q, autoescape=True)
    story = select(Testimony.id).where(Testimony.case_id == Case.id, match(Testimony.text)).correlate(Case).exists()
    evidence = select(CaseEvidence.id).where(CaseEvidence.case_id == Case.id,
        or_(match(CaseEvidence.context), match(CaseEvidence.link))).correlate(Case).exists()
    documents = select(CaseDocument.id).where(CaseDocument.case_id == Case.id, match(CaseDocument.title)).correlate(Case).exists()
    profile_alias = select(User.id).where(User.id == Case.user_id, match(User.survivor_alias)).correlate(Case).exists()
    condition = or_(match(Case.case_no), match(Case.survivor_alias), profile_alias, match(Case.issue_type), story, evidence, documents)
    base = select(Case).where(*scope, condition)
    total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0
    cases = (await db.scalars(base.order_by(Case.last_updated.desc(), Case.id).offset(offset).limit(limit))).all()
    owner_ids = {case.user_id for case in cases if case.user_id}
    aliases = dict((await db.execute(select(User.id, User.survivor_alias).where(User.id.in_(owner_ids)))).all()) if owner_ids else {}
    items = [SearchItem(id=str(c.id), kind='case', title=f'Case {c.case_no}',
        detail=f'{survivor_display_name(c, aliases.get(c.user_id))} · {c.status.replace("_", " ").capitalize()} · {c.issue_type or "Awaiting classification"}', href=case_url(dashboard, c.id)) for c in cases]
    # Staff directory is scoped independently; survivors/lawyers cannot enumerate users.
    if dashboard == 'organisation':
        people_scope = [User.organization_key == user.organization_key, User.role.in_(['lawyer', 'organisation']),
            or_(match(User.first_name), match(User.last_name), match(User.email))]
        count = await db.scalar(select(func.count(User.id)).where(*people_scope)) or 0
        people_offset = max(0, offset - total)
        if len(items) < limit and offset + len(items) >= total:
            people = (await db.scalars(select(User).where(*people_scope).order_by(User.first_name, User.id)
                .offset(people_offset).limit(limit-len(items)))).all()
            items += [SearchItem(id=str(p.id), kind='person', title=' '.join(filter(None,[p.first_name,p.last_name])) or p.email,
                detail='Lawyer' if p.role == 'lawyer' else 'Organization staff', href='/organisation/users' if p.role == 'lawyer' else '/organisation/team') for p in people]
        total += count
    return SearchResult(items=items, total=total, offset=offset, limit=limit)


class NotificationOptions(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    cases: bool = True
    messages: bool = True
    feedback: bool = True


class NotificationItem(BaseModel):
    id: str
    category: str
    title: str
    detail: str
    href: str
    at: datetime
    read: bool = False


class NotificationPage(BaseModel):
    items: list[NotificationItem]
    unread_count: int
    window_limit: int = 100


async def preference(db, user, lock=False):
    stmt = select(WorkspacePreference).where(WorkspacePreference.user_id == user.id)
    if lock: stmt = stmt.with_for_update()
    return await db.scalar(stmt)


async def locked_preference(db, user):
    # Serialize first creation and writes against a stable parent row.
    await db.execute(select(User.id).where(User.id == user.id).with_for_update())
    row = await preference(db,user,True)
    if row is None:
        row = WorkspacePreference(user_id=user.id, notifications=dict(DEFAULTS), read_events={})
        db.add(row); await db.flush()
    return row


@router.get('/preferences', response_model=NotificationOptions)
async def get_preferences(response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    row = await preference(db,user)
    return row.notifications if row else DEFAULTS


@router.patch('/preferences', response_model=NotificationOptions, summary='Save my in-app notification preferences')
async def save_preferences(payload: NotificationOptions, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    row = await locked_preference(db,user); row.notifications = payload.model_dump(); await db.commit()
    response.headers['Cache-Control'] = 'private, no-store'
    return row.notifications


async def notifications(db, user, dashboard):
    scope = case_scope(user,dashboard); row = await preference(db,user)
    options = row.notifications if row else DEFAULTS; reads = row.read_events if row else {}
    items = []
    def add(key, category, title, detail, href, at, already_read=False):
        event_id = sha256(key.encode()).hexdigest()
        items.append(NotificationItem(id=event_id, category=category, title=title, detail=detail,
            href=href, at=utc(at), read=event_id in reads or already_read))
    if dashboard in ('organisation', 'lawyer'):
        # Safeguarding requests remain visible even when routine case updates are muted.
        from system.models.audit import AuditLog
        events = (await db.execute(select(AuditLog, Case).join(Case,
            func.replace(AuditLog.resource_id, '-', '') == func.replace(func.cast(Case.id, String), '-', '')
        ).where(*scope, Case.status != 'closed', AuditLog.resource_type == 'case',
            AuditLog.description == 'Urgent safety review requested'
        ).order_by(AuditLog.date_added.desc(), AuditLog.id.desc()).limit(100))).all()
        for event, case in events:
            add(f'urgent:{event.id}', 'safety', f'Urgent safety review · Case {case.case_no}',
                'Review the survivor’s safe-contact instructions before responding.', case_url(dashboard, case.id), event.date_added)
    if options.get('cases',True):
        # Current case updates, not fabricated historical events. New changes produce a new event key.
        cases=(await db.scalars(select(Case).where(*scope, Case.status != 'draft').order_by(Case.last_updated.desc(),Case.id).limit(100))).all()
        for c in cases:
            if dashboard == 'survivor' and c.last_checkin_at:
                from mailer.checkins import eligible, CHECKIN_TEXT
                if eligible(c):
                    add(f'waiting:{c.id}:{utc(c.last_checkin_at).isoformat()}', 'cases', 'An update from the organization', CHECKIN_TEXT, case_url(dashboard,c.id), c.last_checkin_at)
            add(f'case:{c.id}:{utc(c.last_updated).isoformat()}', 'cases', f'Case {c.case_no} updated',
                c.status.replace('_',' ').capitalize(),case_url(dashboard,c.id),c.last_updated)
    if dashboard == 'survivor' and options.get('cases', True):
        from cases.models.transcription import RecordingSession
        ready = (await db.scalars(select(RecordingSession).where(RecordingSession.user_id == user.id,
            RecordingSession.status == 'ready', RecordingSession.ready_at.is_not(None)).order_by(RecordingSession.ready_at.desc()).limit(50))).all()
        for recording in ready:
            case = await db.get(Case, recording.case_id)
            if case and case.status != 'closed':
                href = f'/survivor/reports/new/testimony?caseId={case.id}' if case.status == 'draft' else f'/survivor/cases/{case.id}?tab=testimony'
                add(f'transcript:{recording.id}', 'cases', 'Your transcript is ready', 'Review your transcript and add it to your story.', href, recording.ready_at)
    if dashboard in ('survivor', 'lawyer') and options.get('messages',True):
        rows=(await db.execute(select(Message,Conversation,Case,ConversationParticipant.last_read_at)
            .join(Conversation,Conversation.id==Message.conversation_id).join(Case,Case.id==Conversation.case_id)
            .join(ConversationParticipant,and_(ConversationParticipant.conversation_id==Conversation.id,ConversationParticipant.user_id==user.id))
            .where(*scope, Case.status!='draft', Message.sender_id!=user.id,
                or_(Message.receiver_id.is_(None), Message.receiver_id==user.id))
            .order_by(Message.date_added.desc(),Message.id).limit(200))).all()
        for m,conversation,c,last_read in rows:
            if conversation.case_thread_key:
                expected=f'{c.id}:{c.assigned_lawyer_id}:{c.assignment_revision or "initial"}'
                if not c.lawyer_sharing_allowed or conversation.case_thread_key!=expected or user.id not in [c.user_id,c.assigned_lawyer_id]: continue
            add(f'message:{m.id}', 'messages',f'New message · Case {c.case_no}', 'Open the case conversation to read it.',
                case_url(dashboard,c.id),m.date_added,bool(last_read and utc(last_read)>=utc(m.date_added)))
    if options.get('feedback',True):
        staff = dashboard=='organisation'
        ticket_scope = FeedbackTicket.organization_key==user.organization_key if staff else FeedbackTicket.reporter_id==user.id
        tickets=(await db.scalars(select(FeedbackTicket).where(ticket_scope).order_by(FeedbackTicket.last_updated.desc(),FeedbackTicket.id).limit(100))).all()
        public_updates = {}
        if not staff and tickets:
            public_updates = dict((await db.execute(select(FeedbackEntry.ticket_id, func.max(FeedbackEntry.date_added)).where(
                FeedbackEntry.ticket_id.in_([t.id for t in tickets]), FeedbackEntry.internal.is_(False), FeedbackEntry.author_id != user.id
            ).group_by(FeedbackEntry.ticket_id))).all())
        for t in tickets:
            # Reporters are notified by public events only: internal notes must not leak through timestamps/counts.
            if staff:
                at=t.last_updated
            else:
                public_at=public_updates.get(t.id)
                if not public_at: continue
                at=public_at
            add(f'feedback:{t.id}:{utc(at).isoformat()}', 'feedback', f'Feedback FDB-{str(t.id).replace("-", "")[:10].upper()}',
                'Feedback activity is available.',f'/{root(dashboard)}/feedback?scope={"inbox" if staff else "mine"}&ticket={t.id}',at)
    items.sort(key=lambda item:(item.category == 'safety' and not item.read,item.at,item.id),reverse=True)
    return items[:100]


@router.get('/notifications', response_model=NotificationPage, summary='Read my latest authorized in-app activity')
async def get_notifications(response: Response, dashboard: Dashboard, db: AsyncSession=Depends(get_db), user: User=Depends(get_current_user)):
    response.headers['Cache-Control']='private, no-store'
    items=await notifications(db,user,dashboard)
    return NotificationPage(items=items,unread_count=sum(not i.read for i in items))


class MarkRead(BaseModel):
    model_config=ConfigDict(extra='forbid')
    ids: list[str] = Field(default_factory=list,max_length=100)
    all: bool = False


@router.post('/notifications/read', response_model=NotificationPage)
async def mark_read(payload: MarkRead, response: Response, dashboard: Dashboard, db: AsyncSession=Depends(get_db), user: User=Depends(get_current_user)):
    authorize(user,dashboard)
    row=await locked_preference(db,user)
    items=await notifications(db,user,dashboard)
    allowed={item.id for item in items}; chosen=allowed if payload.all else set(payload.ids)
    if not chosen.issubset(allowed): raise HTTPException(404,'Notification was not found.')
    read=dict(row.read_events); now=datetime.now(timezone.utc).isoformat()
    for key in chosen: read[key]=now
    row.read_events=dict(sorted(read.items(),key=lambda pair:pair[1])[-1000:])
    await db.commit(); response.headers['Cache-Control']='private, no-store'
    updated=[item.model_copy(update={'read':item.read or item.id in chosen}) for item in items]
    return NotificationPage(items=updated,unread_count=sum(not i.read for i in updated))
