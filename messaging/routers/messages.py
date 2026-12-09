from datetime import datetime, timezone
import mimetypes
from typing import Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from assets.models.assets import Asset
from includes.services import get_storage_service
from includes.utils.database import get_db
from messaging.access import require_conversation_access
from messaging.models.conversation import Conversation, ConversationParticipant
from messaging.models.message import Message, MessageAttachment
from messaging.schemas import (
    MarkMessagesReadResponse,
    MessageResponse,
)
from messaging.services.connection_manager import connection_manager
from users.dependencies import get_current_user
from users.models.users import User

router = APIRouter(
    prefix="/conversations/{conversation_id}/messages", tags=["Messaging - Messages"]
)


@router.post(
    "",
    response_model=MessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Send a message in a conversation",
    description="Sends a text message and/or file attachments to a conversation thread. Real-time updates are pushed to active WebSocket clients.",
)
async def send_message(
    conversation_id: UUID,
    content: Optional[str] = Form(None, description="Optional message text content"),
    receiver_id: Optional[UUID] = Form(
        None, description="Optional direct recipient user ID"
    ),
    files: Optional[list[UploadFile]] = File(
        None, description="Optional file attachments"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MessageResponse:
    conv_query = (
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
    )
    conv_res = await db.execute(conv_query)
    conversation = conv_res.unique().scalar_one_or_none()

    if conversation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Conversation with ID '{conversation_id}' was not found.",
        )

    await require_conversation_access(db, current_user, conversation_id)
    if conversation.case_thread_key:
        from cases.models.cases import Case
        case = await db.get(Case, conversation.case_id)
        if case.status == "closed": raise HTTPException(409, "This case is closed. Messages are read-only.")

    if receiver_id is not None:
        receiver = await db.get(User, receiver_id)
        if receiver is None:
            raise HTTPException(status_code=422, detail="Choose a conversation participant as the recipient.")
        try:
            await require_conversation_access(db, receiver, conversation_id)
        except HTTPException:
            raise HTTPException(status_code=422, detail="Choose a conversation participant as the recipient.") from None

    valid_files = [f for f in (files or []) if f.filename]
    if not content and not valid_files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You must provide message content or at least one file attachment.",
        )

    message = Message(
        conversation_id=conversation_id,
        sender_id=current_user.id,
        receiver_id=receiver_id,
        content=content,
        is_read=False,
    )
    db.add(message)
    await db.flush()

    storage_service = get_storage_service()
    for upload in valid_files:
        file_bytes = await upload.read()
        if not file_bytes:
            continue

        original_filename = upload.filename or "attachment"
        mime_type = (
            upload.content_type
            or mimetypes.guess_type(original_filename)[0]
            or "application/octet-stream"
        )
        attachment_id = uuid4()
        storage_key = f"messages/{conversation_id}/{attachment_id}_{original_filename}"

        upload_res = await storage_service.upload(
            key=storage_key,
            data=file_bytes,
            content_type=mime_type,
            is_public=False,
            metadata={
                "original_filename": original_filename,
                "conversation_id": str(conversation_id),
                "message_id": str(message.id),
                "sender_id": str(current_user.id),
            },
        )

        if not upload_res.success:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to store attachment '{original_filename}': {upload_res.error}",
            )

        asset = Asset(
            id=attachment_id,
            original_filename=original_filename,
            mime_type=mime_type,
            size_bytes=len(file_bytes),
            checksum=upload_res.checksum,
            provider=upload_res.provider,
            bucket=upload_res.bucket,
            storage_key=upload_res.storage_key,
            url=upload_res.url,
            is_public=False,
            storage_metadata=upload_res.raw_response or {},
        )
        db.add(asset)
        await db.flush()

        attachment = MessageAttachment(
            message_id=message.id,
            media_id=asset.id,
            filename=original_filename,
            mime_type=mime_type,
            file_size=len(file_bytes),
        )
        db.add(attachment)

    conversation.last_updated = datetime.now(timezone.utc)
    await db.commit()

    reloaded_res = await db.execute(
        select(Message)
        .where(Message.id == message.id)
        .options(
            selectinload(Message.sender),
            selectinload(Message.receiver),
            selectinload(Message.attachments).selectinload(MessageAttachment.media),
        )
    )
    saved_message = reloaded_res.scalar_one()
    message_response = MessageResponse.model_validate(saved_message, context={"case": conversation.case})

    await connection_manager.broadcast_to_conversation(
        conversation_id,
        {
            "event": "new_message",
            "data": message_response.model_dump(mode="json"),
        },
    )

    return message_response


@router.get(
    "",
    response_model=list[MessageResponse],
    summary="Get message history for a conversation",
    description="Retrieves message history for a conversation thread ordered by time ascending.",
)
async def get_messages(
    conversation_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[MessageResponse]:
    # Verify access
    conv_query = (
        select(Conversation.id)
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
    )
    conv_res = await db.execute(conv_query)
    if conv_res.unique().scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Conversation with ID '{conversation_id}' was not found.",
        )

    conversation = await require_conversation_access(db, current_user, conversation_id)
    query = (
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.date_added.asc())
        .options(
            selectinload(Message.sender),
            selectinload(Message.receiver),
            selectinload(Message.attachments).selectinload(MessageAttachment.media),
        )
    )
    res = await db.execute(query)
    messages = res.scalars().all()

    return [MessageResponse.model_validate(m, context={"case": conversation.case}) for m in messages]


@router.post(
    "/read",
    response_model=MarkMessagesReadResponse,
    summary="Mark conversation messages as read",
    description="Marks all incoming messages in the conversation as read for the current user and notifies active WebSocket clients.",
)
async def mark_messages_read(
    conversation_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MarkMessagesReadResponse:
    await require_conversation_access(db, current_user, conversation_id)
    now = datetime.now(timezone.utc)

    stmt = (
        update(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.sender_id != current_user.id,
            Message.is_read == False,  # noqa: E712
        )
        .values(is_read=True, read_at=now)
    )
    res = await db.execute(stmt)
    marked_count = res.rowcount or 0

    part_stmt = (
        update(ConversationParticipant)
        .where(
            ConversationParticipant.conversation_id == conversation_id,
            ConversationParticipant.user_id == current_user.id,
        )
        .values(last_read_at=now)
    )
    await db.execute(part_stmt)
    await db.commit()

    if marked_count > 0:
        await connection_manager.broadcast_to_conversation(
            conversation_id,
            {
                "event": "messages_read",
                "data": {
                    "conversation_id": str(conversation_id),
                    "reader_id": str(current_user.id),
                    "read_at": now.isoformat(),
                    "marked_count": marked_count,
                },
            },
        )

    return MarkMessagesReadResponse(
        conversation_id=conversation_id,
        marked_count=marked_count,
        read_at=now,
    )
