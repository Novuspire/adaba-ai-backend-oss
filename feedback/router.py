"""Feedback belongs to the reporter and their organization, never to a case thread."""
import asyncio
import hashlib
import logging
import os
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4
import warnings

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from configs.app import app_settings
from feedback.schemas import Category, Status, Dashboard, TicketDetail, TicketPage, FeedbackCapabilities, FeedbackAssignee
from feedback.models.tickets import FeedbackTicket, FeedbackEntry, FeedbackScreenshot
from includes.services import get_storage_service
from includes.utils.database import get_db
from users.authorization import has_role, is_developer
from users.dependencies import get_current_user
from users.models.users import User
from users.identity import account_display_name

router = APIRouter(prefix='/feedback', tags=['Feedback'])
MAX_FILE = 2 * 1024 * 1024
MAX_TOTAL = 4 * 1024 * 1024
logger = logging.getLogger(__name__)


def manages(user):
    return user.role == 'organisation' or is_developer(user)


def manages_ticket(user, ticket):
    return is_developer(user) or (user.role == 'organisation' and user.organization_key == ticket.organization_key)


def require_manager(user):
    if not manages(user): raise HTTPException(403, 'Feedback inbox access requires organization staff or developer access.')


async def ticket_access(db, user, ticket_id, *, lock=False):
    query = select(FeedbackTicket).where(FeedbackTicket.id == ticket_id)
    if lock: query = query.with_for_update()
    ticket = await db.scalar(query)
    if ticket is None or not (ticket.reporter_id == user.id or is_developer(user) or
        manages_ticket(user, ticket)):
        raise HTTPException(404, 'Feedback was not found.')
    return ticket


def label(user):
    return account_display_name(user)


def utc_timestamp(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def summary(ticket):
    return {'id': str(ticket.id), 'reference': 'FDB-' + ticket.id.hex[:10].upper(),
        'title': ticket.title, 'category': ticket.category, 'dashboard': ticket.dashboard,
        'status': ticket.status, 'created_at': utc_timestamp(ticket.date_added), 'updated_at': utc_timestamp(ticket.last_updated),
        'assignee_id': str(ticket.assignee_id) if ticket.assignee_id else None}


async def detail(db, user, ticket):
    manager = manages_ticket(user, ticket)
    filters = [FeedbackEntry.ticket_id == ticket.id]
    if not manager: filters.append(FeedbackEntry.internal.is_(False))
    entries = (await db.execute(select(FeedbackEntry, User).join(User, User.id == FeedbackEntry.author_id)
        .where(*filters).order_by(FeedbackEntry.date_added, FeedbackEntry.id))).all()
    screenshots = (await db.scalars(select(FeedbackScreenshot).where(FeedbackScreenshot.ticket_id == ticket.id))).all()
    reporter = await db.get(User, ticket.reporter_id)
    assignee = await db.get(User, ticket.assignee_id) if ticket.assignee_id else None
    return {**summary(ticket), 'description': ticket.description, 'page_path': ticket.page_path,
        'app_version': ticket.app_version, 'reporter_label': label(reporter), 'reporter_id': str(reporter.id),
        'assignee_label': label(assignee) if assignee else None, 'can_manage': manager,
        'screenshots': [{'id': str(x.id), 'filename': x.filename, 'size_bytes': x.size_bytes} for x in screenshots],
        'entries': [{'id': str(x.id), 'body': x.body, 'internal': x.internal, 'kind': x.kind,
                     'author_label': label(author), 'created_at': utc_timestamp(x.date_added)} for x, author in entries]}


class Submission(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    request_id: UUID
    title: str = Field(min_length=3, max_length=160)
    description: str = Field(min_length=10, max_length=6000)
    category: Category
    dashboard: Dashboard
    page_path: str = Field(default='', max_length=500)

    @field_validator('page_path')
    @classmethod
    def safe_path(cls, value):
        # Keep navigation context; omit queries, fragments, tokens and external URLs.
        if value and (not value.startswith('/') or value.startswith('//') or '\\' in value):
            raise ValueError('Use a local page path.')
        return value.split('?')[0].split('#')[0]


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    body: str = Field(min_length=1, max_length=6000)
    internal: bool = False
    request_id: UUID = Field(default_factory=uuid4)


class Update(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Status | None = None
    assignee_id: UUID | None = None


def clean_image(data):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as image:
                if image.format not in {'PNG', 'JPEG', 'WEBP'} or image.width * image.height > 16_000_000:
                    raise ValueError('Unsupported or oversized image.')
                image.load()
                output = BytesIO()
                # Re-encode pixels without EXIF, GPS, comments or active file content.
                image.convert('RGB').save(output, 'PNG')
                result = output.getvalue()
                if len(result) > MAX_TOTAL: raise ValueError('Image is too large after processing.')
                return result
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise HTTPException(422, 'Use a valid PNG, JPEG or WebP screenshot up to 16 megapixels.')


@router.get('/capabilities', response_model=FeedbackCapabilities, summary='Read feedback access and limits')
async def capabilities(response: Response, user: User = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    return {'can_manage': manages(user), 'max_files': 3, 'max_file_bytes': MAX_FILE, 'max_total_bytes': MAX_TOTAL}


@router.get('/assignees', response_model=list[FeedbackAssignee], summary='List staff eligible to handle feedback')
async def assignees(response: Response, ticket_id: UUID | None = None, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    require_manager(user)
    response.headers['Cache-Control'] = 'private, no-store'
    ticket = await ticket_access(db, user, ticket_id) if ticket_id else None
    if ticket and not manages_ticket(user, ticket): raise HTTPException(403, 'This feedback belongs to another organization.')
    organization = ticket.organization_key if ticket else user.organization_key
    from sqlalchemy import and_
    users = (await db.scalars(select(User).where(or_(and_(User.organization_key == organization,
        User.role == 'organisation'), User.id == user.id)).order_by(User.email))).all()
    return [{'id': str(x.id), 'label': label(x)} for x in users if manages(x)]


@router.get('', response_model=TicketPage, summary='List your feedback or the organization feedback inbox')
async def listing(response: Response, scope: Literal['mine','inbox'] = 'mine', status: Status | None = None,
                  category: Category | None = None, dashboard: Dashboard | None = None,
                  offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100),
                  db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    filters = []
    if scope == 'inbox':
        require_manager(user)
        if not is_developer(user): filters.append(FeedbackTicket.organization_key == user.organization_key)
    else: filters.append(FeedbackTicket.reporter_id == user.id)
    for column, value in [(FeedbackTicket.status,status),(FeedbackTicket.category,category),(FeedbackTicket.dashboard,dashboard)]:
        if value: filters.append(column == value)
    total = await db.scalar(select(func.count()).select_from(FeedbackTicket).where(*filters))
    rows = (await db.scalars(select(FeedbackTicket).where(*filters)
        .order_by(FeedbackTicket.last_updated.desc(), FeedbackTicket.id.desc()).offset(offset).limit(limit))).all()
    return {'items': [summary(x) for x in rows], 'total': total, 'offset': offset, 'limit': limit}


@router.post('', status_code=201, response_model=TicketDetail, summary='Submit feedback with optional private screenshots',
    description='Authenticated users can submit for dashboards they can access. Up to three PNG/JPEG/WebP screenshots, 2 MiB each and 4 MiB total. Images are decoded and re-encoded without metadata. request_id makes retries safe. Staff inbox access is organization-scoped; the configured developer exception is explicit.')
async def submit(response: Response, metadata: str = Form(..., max_length=10000),
                 screenshots: list[UploadFile] = File(default=[]), db: AsyncSession = Depends(get_db),
                 user: User = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    from pydantic import ValidationError
    try: payload = Submission.model_validate_json(metadata)
    except ValidationError: raise HTTPException(422, 'Check the feedback title, message, category and dashboard.')
    if not has_role(user, payload.dashboard): raise HTTPException(403, 'You cannot submit for this dashboard.')
    if len(screenshots) > 3: raise HTTPException(422, 'Attach up to three screenshots.')
    digest = hashlib.sha256(payload.model_dump_json(exclude={'request_id'}).encode())
    images = []; total = 0
    for upload in screenshots:
        raw = await upload.read(MAX_FILE + 1); total += len(raw)
        if not raw or len(raw) > MAX_FILE or total > MAX_TOTAL:
            raise HTTPException(413, 'Screenshots must be up to 2 MB each and 4 MB combined.')
        digest.update(raw)
        images.append((Path(upload.filename or 'screenshot').name[:200], await asyncio.to_thread(clean_image, raw)))
    # Serialize per-reporter creation and rate counting, including duplicate retries.
    await db.scalar(select(User).where(User.id == user.id).with_for_update())
    existing = await db.get(FeedbackTicket, payload.request_id)
    if existing:
        if existing.reporter_id != user.id or existing.request_digest != digest.hexdigest():
            raise HTTPException(409, 'This submission reference is already in use. Start a new feedback report.')
        return await detail(db, user, existing)
    recent = await db.scalar(select(func.count()).select_from(FeedbackTicket).where(
        FeedbackTicket.reporter_id == user.id, FeedbackTicket.date_added >= datetime.now(timezone.utc) - timedelta(days=1)))
    if recent >= 50: raise HTTPException(429, 'You have submitted many reports today. Please try again tomorrow.')
    ticket = FeedbackTicket(id=payload.request_id, reporter_id=user.id, organization_key=user.organization_key,
        dashboard=payload.dashboard, category=payload.category, title=payload.title, description=payload.description,
        page_path=payload.page_path, app_version=os.getenv('APP_RELEASE', os.getenv('GIT_SHA', app_settings.version))[:100],
        status='new', request_digest=digest.hexdigest())
    stored = []; storage = get_storage_service() if images else None
    try:
        db.add(ticket); await db.flush()
        for filename, data in images:
            image_id = uuid4(); key = f'feedback/{ticket.id}/{image_id}.png'
            result = await storage.upload(key=key, data=data, content_type='image/png', is_public=False)
            if not result.success: raise HTTPException(503, 'Screenshot storage is unavailable. Your feedback has not been submitted; please retry.')
            stored.append((result.storage_key, result.bucket))
            db.add(FeedbackScreenshot(id=image_id, ticket_id=ticket.id, filename=filename,
                storage_key=result.storage_key, bucket=result.bucket, size_bytes=len(data)))
        await db.commit()
    except Exception:
        await db.rollback()
        for key, bucket in stored:
            try: await storage.delete(key=key, bucket=bucket)
            except Exception: logger.exception('Could not remove an uncommitted feedback screenshot')
        raise
    return await detail(db, user, ticket)


@router.get('/{ticket_id}', response_model=TicketDetail, summary='Read feedback and permitted replies')
async def read(ticket_id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await detail(db, user, await ticket_access(db, user, ticket_id))


@router.post('/{ticket_id}/replies', status_code=201, response_model=TicketDetail, summary='Reply to feedback or add a private staff note')
async def reply(ticket_id: UUID, payload: Reply, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    ticket = await ticket_access(db, user, ticket_id, lock=True)
    if payload.internal and not manages_ticket(user, ticket): raise HTTPException(403, 'Only staff in this organization can add internal notes.')
    existing = await db.get(FeedbackEntry, payload.request_id)
    if existing:
        if existing.ticket_id != ticket.id or existing.author_id != user.id or existing.body != payload.body or existing.internal != payload.internal:
            raise HTTPException(409, 'This reply reference is already in use.')
        return await detail(db, user, ticket)
    count = await db.scalar(select(func.count()).select_from(FeedbackEntry).where(FeedbackEntry.ticket_id == ticket.id))
    if count >= 500: raise HTTPException(422, 'This conversation has reached its limit. Please open a follow-up report.')
    if ticket.status == 'closed': raise HTTPException(409, 'This feedback is closed. Staff can reopen it before replying.')
    db.add(FeedbackEntry(id=payload.request_id, ticket_id=ticket.id, author_id=user.id, body=payload.body, internal=payload.internal, kind='reply'))
    ticket.last_updated = datetime.now(timezone.utc)
    from mailer.service import enqueue_feedback, wake
    if not payload.internal and user.id != ticket.reporter_id:
        await enqueue_feedback(db, ticket, f'feedback:{payload.request_id}')
    await db.commit()
    await wake()
    return await detail(db, user, ticket)


@router.patch('/{ticket_id}', response_model=TicketDetail, summary='Update feedback status or assign an issue to staff')
async def update_ticket(ticket_id: UUID, payload: Update, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    require_manager(user)
    response.headers['Cache-Control'] = 'private, no-store'
    ticket = await ticket_access(db, user, ticket_id, lock=True)
    if not manages_ticket(user, ticket): raise HTTPException(403, 'Only staff in this organization can manage this feedback.')
    if 'status' in payload.model_fields_set and payload.status is None: raise HTTPException(422, 'Choose a status.')
    if payload.status and payload.status != ticket.status:
        db.add(FeedbackEntry(ticket_id=ticket.id, author_id=user.id,
            body=f'Status changed to {payload.status.replace("_", " ")}.', internal=False, kind='status'))
        ticket.status = payload.status
    if 'assignee_id' in payload.model_fields_set:
        assignee = await db.get(User, payload.assignee_id) if payload.assignee_id else None
        if payload.assignee_id and (not assignee or not manages(assignee) or
            (assignee.organization_key != ticket.organization_key and not is_developer(assignee))):
            raise HTTPException(422, 'Choose an eligible staff member in this organization.')
        if ticket.assignee_id != payload.assignee_id:
            db.add(FeedbackEntry(ticket_id=ticket.id, author_id=user.id,
                body='Assigned to ' + label(assignee) + '.' if assignee else 'Assignment removed.', internal=True, kind='assignment'))
            ticket.assignee_id = payload.assignee_id
    ticket.last_updated = datetime.now(timezone.utc)
    await db.commit()
    return await detail(db, user, ticket)


@router.get('/{ticket_id}/screenshots/{screenshot_id}', summary='Download a private feedback screenshot')
async def screenshot(ticket_id: UUID, screenshot_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    await ticket_access(db, user, ticket_id)
    image = await db.get(FeedbackScreenshot, screenshot_id)
    if not image or image.ticket_id != ticket_id: raise HTTPException(404, 'Screenshot was not found.')
    result = await get_storage_service().download(key=image.storage_key, bucket=image.bucket)
    if not result.success or result.content is None: raise HTTPException(503, 'Screenshot could not be loaded. Please retry.')
    return Response(result.content, media_type='image/png', headers={'Cache-Control':'private, no-store',
        'X-Content-Type-Options':'nosniff', 'Content-Disposition':'inline; filename="screenshot.png"',
        'Content-Security-Policy':"default-src 'none'; sandbox"})
