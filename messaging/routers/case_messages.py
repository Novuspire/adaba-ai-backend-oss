"""Case-bound text messaging. Recipients and assignment identity are server-owned."""
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, and_, or_, update, func
from sqlalchemy.ext.asyncio import AsyncSession
from cases.models.cases import Case
from cases.access import case_can_access
from includes.utils.database import get_db
from messaging.schemas import survivor_display_name
from messaging.models.conversation import Conversation, ConversationParticipant
from messaging.models.message import Message
from users.dependencies import get_current_user
from users.authorization import is_developer
from users.models.users import User

router=APIRouter(prefix='/cases/{case_id}/communication',tags=['Case messaging'])

class SendCaseMessage(BaseModel):
    model_config=ConfigDict(extra='forbid')
    content: str=Field(min_length=1,max_length=4000)
    request_id: UUID
    assignment_token: str=Field(min_length=1,max_length=160)
    kind: Literal['message','clarification']='message'
    assessment_id: UUID | None=None
    event_index: int | None=Field(default=None,ge=0)
    timeline_version: int | None=Field(default=None,ge=0)
    timeline_event_id: str | None=Field(default=None,min_length=1,max_length=100)

class CaseMessage(BaseModel):
    id: UUID
    text: str
    at: datetime
    from_me: bool
    sender_label: str
    is_unread: bool = False
    delivery_status: Literal["sent", "read"] = "sent"

class CaseThread(BaseModel):
    assignment_token: str
    conversation_id: UUID | None
    messages: list[CaseMessage]
    unread_count: int=0
    has_more: bool=False
    can_send: bool
    reason: str | None=None
    survivor_label: str | None=None

async def case_and_key(db,user,case_id):
    case=await db.scalar(select(Case).where(Case.id==case_id).with_for_update())
    # Staff cannot silently join a private lawyer/survivor conversation.
    if case is None or not case_can_access(user,case) or not (user.id in (case.user_id,case.assigned_lawyer_id) or is_developer(user)):
        raise HTTPException(404,'Case was not found.')
    if case.status=='draft': raise HTTPException(409,'Submit this report before using case messages.')
    key=f'{case.id}:{case.assigned_lawyer_id}:{case.assignment_revision or "initial"}'
    return case,key

def unavailable(case):
    if not case.lawyer_sharing_allowed: return 'Sharing with a lawyer is turned off for this report.'
    if not case.assigned_lawyer_id: return 'Messaging becomes available when a lawyer is assigned.'
    if not case.user_id: return 'The survivor account is no longer available.'
    if case.status=='closed': return 'This case is closed. Existing messages are read-only.'
    return None

def present(message,user,case, participant=None, recipient=None, survivor_label=None):
    def aware(value): return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value
    unread = participant is not None and message.sender_id != user.id and (participant.last_read_at is None or aware(message.date_added) > aware(participant.last_read_at))
    return {'id':message.id,'text':message.content or 'Attachment message','at':message.date_added,
        'delivery_status':'read' if recipient and recipient.last_read_at and aware(recipient.last_read_at)>=aware(message.date_added) else 'sent','from_me':message.sender_id==user.id,'is_unread':unread,'sender_label':(survivor_label or survivor_display_name(case)) if message.sender_id==case.user_id else 'Assigned lawyer' if message.sender_id==case.assigned_lawyer_id else 'Developer (test access)'}

async def current_survivor_label(db, case):
    alias = await db.scalar(select(User.survivor_alias).where(User.id == case.user_id)) if case.user_id else None
    return survivor_display_name(case, alias)

@router.get('',response_model=CaseThread,summary='Read the current assignment conversation',description='Only the survivor and current assigned lawyer may read this thread. The configured developer exception remains explicit. Returns the latest 50 messages; pass the oldest message ID as before to read earlier history. Reads do not mark messages as read.')
async def read_thread(case_id:UUID,response:Response,before:UUID|None=None,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    case,key=await case_and_key(db,user,case_id)
    survivor_label=await current_survivor_label(db,case)
    response.headers['Cache-Control']='private, no-store'
    reason=unavailable(case)
    if not case.lawyer_sharing_allowed: return {'assignment_token':key,'conversation_id':None,'messages':[],'can_send':False,'reason':reason,'survivor_label':survivor_label}
    thread=await db.scalar(select(Conversation).where(Conversation.case_thread_key==key))
    if not thread: return {'assignment_token':key,'conversation_id':None,'messages':[],'can_send':reason is None,'reason':reason,'survivor_label':survivor_label}
    participant=await db.scalar(select(ConversationParticipant).where(ConversationParticipant.conversation_id==thread.id, ConversationParticipant.user_id==user.id))
    unread_count = await db.scalar(select(func.count(Message.id)).where(Message.conversation_id==thread.id, Message.sender_id!=user.id, *([Message.date_added>participant.last_read_at] if participant and participant.last_read_at else []))) if participant else 0
    recipient_id = case.assigned_lawyer_id if user.id==case.user_id else case.user_id
    recipient = await db.scalar(select(ConversationParticipant).where(ConversationParticipant.conversation_id==thread.id, ConversationParticipant.user_id==recipient_id))
    filters=[Message.conversation_id==thread.id]
    if before:
        cursor=await db.get(Message,before)
        if not cursor or cursor.conversation_id!=thread.id: raise HTTPException(404,'Message was not found.')
        filters.append(or_(Message.date_added<cursor.date_added,and_(Message.date_added==cursor.date_added,Message.id<cursor.id)))
    rows=(await db.scalars(select(Message).where(*filters).order_by(Message.date_added.desc(),Message.id.desc()).limit(51))).all()
    return {'assignment_token':key,'conversation_id':thread.id,'messages':[present(m,user,case,participant,recipient,survivor_label) for m in reversed(rows[:50])], 'unread_count':unread_count, 'has_more':len(rows)>50,'can_send':reason is None,'reason':reason,'survivor_label':survivor_label}

@router.post('',response_model=CaseMessage,status_code=201,summary='Send a case message or timeline clarification',description='Creates/reuses an assignment-specific survivor/lawyer thread. Recipient identity is derived from the case. request_id makes retries safe. Clarification context is read from the current assessment on the server, and is not treated as evidence or a verified finding.')
async def send(case_id:UUID,payload:SendCaseMessage,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    case,key=await case_and_key(db,user,case_id)
    survivor_label=await current_survivor_label(db,case)
    reason=unavailable(case)
    if reason: raise HTTPException(409,reason)
    if payload.assignment_token!=key: raise HTTPException(409,"The assigned lawyer changed. Reload the case before sending.")
    content=payload.content.strip()
    if not content: raise HTTPException(422,'Write a message before sending.')
    thread=await db.scalar(select(Conversation).where(Conversation.case_thread_key==key))
    existing=await db.scalar(select(Message).where(Message.client_request_id==str(payload.request_id)))
    if existing:
        if not thread or existing.conversation_id!=thread.id or existing.sender_id!=user.id: raise HTTPException(409,'This request ID has already been used.')
        matches = existing.content == content if payload.kind == "message" else bool(existing.content and existing.content.startswith("Clarification requested\n") and existing.content.endswith("\n\n" + content))
        if not matches: raise HTTPException(409,"This request ID belongs to a different message.")
        return present(existing,user,case,survivor_label=survivor_label)
    if payload.kind=='clarification':
        if user.id!=case.assigned_lawyer_id and not is_developer(user): raise HTTPException(403,'Only the assigned lawyer can request clarification.')
        if payload.timeline_version is not None or payload.timeline_event_id is not None:
            if payload.timeline_version is None or payload.timeline_event_id is None or payload.event_index is not None:
                raise HTTPException(422, 'Choose one current timeline event and its version.')
            from cases.timeline import timeline_view
            timeline = await timeline_view(db, case, include_private=False)
            if timeline['version'] != payload.timeline_version or str(timeline['assessment_id']) != str(payload.assessment_id):
                raise HTTPException(409, 'The timeline changed. Reload before requesting clarification.')
            event = next((item for item in timeline['events'] if item['id'] == payload.timeline_event_id), None)
            if event is None:
                raise HTTPException(422, 'Choose a current shared timeline event.')
        else:
            from cases.review import get_assessment
            record=(await get_assessment(case_id,db,user))['assessment']
            if not record or str(record['id'])!=str(payload.assessment_id): raise HTTPException(409,'The assessment changed. Reload the timeline before requesting clarification.')
            events=record['result'].get('timeline',[])
            if payload.event_index is None or payload.event_index>=len(events): raise HTTPException(422,'Choose a current timeline event.')
            event=events[payload.event_index]
        content=f'Clarification requested\nReported event: {event.get("reported_time") or "Time unknown"} — {event["text"]}\n\n{content}'
    elif any(value is not None for value in (payload.assessment_id, payload.event_index, payload.timeline_version, payload.timeline_event_id)):
        raise HTTPException(422,'Timeline context is only allowed for a clarification request.')
    if payload.kind == 'clarification':
        case.action_needed = True
        if case.status == 'court_ready': case.status = 'lawyer_assigned'
    if not thread:
        thread=Conversation(case_id=case.id,case_thread_key=key,title=f'Case {case.case_no} discussion',created_by_id=user.id)
        db.add(thread);await db.flush()
        for uid in {case.user_id,case.assigned_lawyer_id,user.id}:
            db.add(ConversationParticipant(conversation_id=thread.id,user_id=uid))
    recipient=case.assigned_lawyer_id if user.id==case.user_id else case.user_id
    message=Message(conversation_id=thread.id,sender_id=user.id,receiver_id=recipient,content=content,client_request_id=str(payload.request_id))
    db.add(message);thread.last_updated=datetime.now(timezone.utc)
    await db.flush()
    from mailer.service import enqueue, wake
    await enqueue(db, case, recipient, 'clarification' if payload.kind=='clarification' else 'message',
        f'message:{message.id}', message_id=message.id)
    await db.commit();await db.refresh(message)
    await wake()
    return present(message,user,case,survivor_label=survivor_label)

class ReadReceipt(BaseModel):
    through_message_id: UUID

@router.post('/read',summary='Mark the displayed case messages as read')
async def read(case_id:UUID,payload:ReadReceipt,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    case,key=await case_and_key(db,user,case_id)
    if not case.lawyer_sharing_allowed: raise HTTPException(409,'Sharing is turned off for this report.')
    thread=await db.scalar(select(Conversation).where(Conversation.case_thread_key==key))
    message=await db.get(Message,payload.through_message_id)
    if not thread or not message or message.conversation_id!=thread.id: raise HTTPException(404,'Message was not found.')
    await db.execute(update(ConversationParticipant).where(ConversationParticipant.conversation_id==thread.id,ConversationParticipant.user_id==user.id,
        or_(ConversationParticipant.last_read_at.is_(None),ConversationParticipant.last_read_at<message.date_added)).values(last_read_at=message.date_added))
    await db.execute(update(Message).where(Message.conversation_id==thread.id,Message.sender_id!=user.id,Message.date_added<=message.date_added).values(is_read=True,read_at=datetime.now(timezone.utc)))
    await db.commit()
    return {'read':True}
