from uuid import UUID
from fastapi import HTTPException
from sqlalchemy import or_, select
from cases.access import case_can_access
from cases.models.cases import Case
from users.authorization import is_developer
from messaging.models.conversation import Conversation, ConversationParticipant


async def conversation_allowed(db, user, conversation):
    if conversation.case_id is None:
        return not conversation.case_thread_key  # Orphaned case threads are never ordinary chats.
    case = await db.get(Case, conversation.case_id)
    if case is None or case.status == "draft" or not case_can_access(user, case): return False
    if conversation.case_thread_key:
        key=f'{case.id}:{case.assigned_lawyer_id}:{case.assignment_revision or "initial"}'
        return case.lawyer_sharing_allowed and conversation.case_thread_key==key and (user.id in (case.user_id,case.assigned_lawyer_id) or is_developer(user))
    return True


async def require_conversation_access(db, user, conversation_id: UUID):
    conversation = await db.scalar(select(Conversation).outerjoin(ConversationParticipant,
        Conversation.id == ConversationParticipant.conversation_id).where(
        Conversation.id == conversation_id, or_(ConversationParticipant.user_id == user.id,
        Conversation.created_by_id == user.id)).distinct())
    if conversation is None or not await conversation_allowed(db, user, conversation):
        raise HTTPException(status_code=404, detail="Conversation was not found.")
    return conversation
