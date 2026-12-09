from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from cases.models.cases import Case
from cases.access import case_can_access
from messaging.access import conversation_allowed
from includes.utils.database import get_db
from messaging.models.conversation import Conversation, ConversationParticipant
from messaging.models.message import Message, MessageAttachment
from messaging.schemas import (
    ConversationCreate,
    ConversationResponse,
    MessageResponse,
)
from system.models.audit import AuditAction
from system.services.audit import log_audit_event
from users.dependencies import get_current_user
from users.models.users import User

router = APIRouter(prefix="/conversations", tags=["Messaging - Conversations"])


@router.post(
    "",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new conversation",
    description="Creates a new chat conversation thread, optionally associated with a case, and adds participants.",
)
async def create_conversation(
    payload: ConversationCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConversationResponse:
    # 1. Verify case if case_id provided
    case: Case | None = None
    if payload.case_id is not None:
        case_res = await db.execute(select(Case).where(Case.id == payload.case_id))
        case = case_res.scalar_one_or_none()
        if case is None or case.status == "draft" or not case_can_access(current_user, case):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Case with ID '{payload.case_id}' was not found.",
            )

    # 2. Build default title if omitted
    conv_title = payload.title
    if not conv_title and case:
        conv_title = f"Case {case.case_no} Discussion"

    # 3. Create conversation
    conversation = Conversation(
        title=conv_title,
        case_id=payload.case_id,
        created_by_id=current_user.id,
    )
    db.add(conversation)
    await db.flush()

    # 4. Add current user and requested participants
    participant_user_ids = set(payload.participant_ids)
    participant_user_ids.add(current_user.id)

    for uid in participant_user_ids:
        # Verify user exists
        participant_user = await db.get(User, uid)
        if case and (participant_user is None or not case_can_access(participant_user, case)):
            raise HTTPException(status_code=422, detail="A participant is not authorized for this case.")
        if participant_user is not None:
            participant = ConversationParticipant(
                conversation_id=conversation.id,
                user_id=uid,
            )
            db.add(participant)

    await log_audit_event(
        db,
        action=AuditAction.CREATE,
        resource_type="conversation",
        resource_id=conversation.id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Created conversation '{conversation.title or conversation.id}'",
        details={"case_id": str(payload.case_id) if payload.case_id else None},
    )

    await db.commit()

    # 5. Reload conversation with relations
    reloaded_res = await db.execute(
        select(Conversation)
        .where(Conversation.id == conversation.id)
        .options(
            selectinload(Conversation.participants).selectinload(ConversationParticipant.user),
            selectinload(Conversation.created_by),
        )
    )
    saved_conv = reloaded_res.scalar_one()

    return ConversationResponse.model_validate(saved_conv, context={"case": case})


@router.get(
    "",
    response_model=list[ConversationResponse],
    summary="List all conversations for current user",
    description="Returns all conversation threads where the authenticated user is a participant or creator.",
)
async def list_conversations(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ConversationResponse]:
    # Query conversations where user is a participant or creator
    query = (
        select(Conversation)
        .outerjoin(
            ConversationParticipant,
            Conversation.id == ConversationParticipant.conversation_id,
        )
        .where(
            or_(
                ConversationParticipant.user_id == current_user.id,
                Conversation.created_by_id == current_user.id,
            )
        )
        .distinct()
        .order_by(Conversation.last_updated.desc())
        .options(
            selectinload(Conversation.participants).selectinload(ConversationParticipant.user),
            selectinload(Conversation.created_by),
            selectinload(Conversation.messages).selectinload(Message.sender),
            selectinload(Conversation.messages).selectinload(Message.receiver),
            selectinload(Conversation.messages).selectinload(Message.attachments).selectinload(MessageAttachment.media),
        )
    )
    res = await db.execute(query)
    conversations = res.scalars().all()

    response_items: list[ConversationResponse] = []
    for conv in conversations:
        if not await conversation_allowed(db, current_user, conv):
            continue
        # Calculate unread count for current user
        unread_count = 0
        last_message = None

        if conv.messages:
            last_message = MessageResponse.model_validate(conv.messages[-1], context={"case": conv.case})
            unread_count = sum(
                1 for m in conv.messages
                if not m.is_read and m.sender_id != current_user.id
            )

        conv_dict = ConversationResponse.model_validate(conv, context={"case": conv.case})
        conv_dict.last_message = last_message
        conv_dict.unread_count = unread_count
        response_items.append(conv_dict)

    return response_items


@router.get(
    "/{conversation_id}",
    response_model=ConversationResponse,
    summary="Get conversation details by ID",
    description="Retrieves details of a single conversation thread for an authorized participant.",
)
async def get_conversation(
    conversation_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConversationResponse:
    query = (
        select(Conversation)
        .outerjoin(
            ConversationParticipant,
            Conversation.id == ConversationParticipant.conversation_id,
        )
        .where(
            Conversation.id == conversation_id,
            or_(
                ConversationParticipant.user_id == current_user.id,
                Conversation.created_by_id == current_user.id,
            ),
        )
        .options(
            selectinload(Conversation.participants).selectinload(ConversationParticipant.user),
            selectinload(Conversation.created_by),
            selectinload(Conversation.messages).selectinload(Message.sender),
            selectinload(Conversation.messages).selectinload(Message.receiver),
            selectinload(Conversation.messages).selectinload(Message.attachments).selectinload(MessageAttachment.media),
        )
    )
    res = await db.execute(query)
    conv = res.unique().scalar_one_or_none()

    if conv is None or not await conversation_allowed(db, current_user, conv):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Conversation with ID '{conversation_id}' was not found.",
        )

    last_message = None
    unread_count = 0
    if conv.messages:
        last_message = MessageResponse.model_validate(conv.messages[-1], context={"case": conv.case})
        unread_count = sum(
            1 for m in conv.messages
            if not m.is_read and m.sender_id != current_user.id
        )

    conv_resp = ConversationResponse.model_validate(conv, context={"case": conv.case})
    conv_resp.last_message = last_message
    conv_resp.unread_count = unread_count
    return conv_resp
