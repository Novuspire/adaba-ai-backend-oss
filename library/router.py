"""Organization-only private-reference uploads. File bytes bypass the API Lambda."""
import asyncio
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.authorization import is_developer
from users.models.users import User
from library.models.uploads import LibraryUpload
from library.settings import LibrarySettings, MAX_FILE, get_library_settings
from library.storage import sign_upload, verify_upload
from library.metadata import ReferenceDetails
from library.models.references import LegalReference, LegalReferenceEvent
from triage.wake import wake_worker

router = APIRouter(prefix='/library/uploads', tags=['Private library uploads'])
MESSAGES = {
    'invalid_file': 'Choose a readable UTF-8 text document or a valid PDF.',
    'provider_limit': 'Code for Africa rejected the file size. Try a smaller document or ask their team to increase the limit.',
    'provider_rejected': 'Code for Africa could not accept this document. Check sandbox access and allowance.',
    'unconfirmed': 'Confirmation was not received. Search the private library before uploading this document again.',
    'expired': 'The upload expired. Select the document again.',
    'configuration_changed': 'Library settings changed. Contact your administrator.',
    'storage_unavailable': 'The staged file could not be read. Select the document again.',
}

def utcnow(): return datetime.now(timezone.utc)
def aware(value): return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value

def require_access(user, settings):
    if user.role != 'organisation' and not is_developer(user):
        raise HTTPException(403, 'Organization access is required to manage documents.')
    if user.organization_key != settings.organization_key and not is_developer(user):
        raise HTTPException(403, 'No private library is configured for this organization.')
    if not settings.configured:
        raise HTTPException(503, 'Private-library uploads have not been connected yet.')

def summary(job):
    return {'id': str(job.id), 'filename': job.filename, 'library': 'private', 'status': job.status,
            'size_bytes': job.size_bytes, 'receiptId': job.receipt_id,
            'message': MESSAGES.get(job.error_code, ''), 'created_at': aware(job.date_added)}

class StartUpload(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    request_id: UUID
    filename: str = Field(min_length=1, max_length=150)
    size_bytes: int = Field(strict=True, ge=1, le=MAX_FILE)
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    details: ReferenceDetails | None = None
    replaces_id: UUID | None = None
    @field_validator('filename')
    @classmethod
    def valid_filename(cls, value):
        if re.search(r'[\x00-\x1f\x7f/\\]', value) or not re.search(r'\.(txt|md|pdf)$', value, re.I):
            raise ValueError('Choose a TXT, Markdown or PDF document.')
        return value

async def accessible_job(db, user, settings, id, lock=False):
    require_access(user, settings)
    query = select(LibraryUpload).where(LibraryUpload.id == id,
        LibraryUpload.organization_key == settings.organization_key)
    if lock: query = query.with_for_update()
    job = await db.scalar(query)
    if job is None: raise HTTPException(404, 'Upload was not found.')
    return job

@router.post('', status_code=201, summary='Reserve a checksum-bound direct upload, up to 50 MB')
async def start(payload: StartUpload, response: Response, db: AsyncSession = Depends(get_db),
                user: User = Depends(get_current_user), settings: LibrarySettings = Depends(get_library_settings)):
    require_access(user, settings)
    # Serialize reservations per account, bound outstanding storage, and make retries idempotent.
    await db.scalar(select(User).where(User.id == user.id).with_for_update())
    job = await db.get(LibraryUpload, payload.request_id)
    if job:
        if job.uploader_id != user.id or job.organization_key != settings.organization_key or (job.filename, job.size_bytes, job.sha256) != (payload.filename, payload.size_bytes, payload.sha256):
            raise HTTPException(409, 'This upload reference is already in use.')
        reference = await db.get(LegalReference, job.id)
        if payload.details and reference and reference.details != payload.details.model_dump():
            raise HTTPException(409, 'Document details changed. Start a new upload.')
        if job.status != 'awaiting_upload' or aware(job.expires_at) <= utcnow():
            raise HTTPException(409, 'This upload has already started or expired. Refresh its status.')
    else:
        count = await db.scalar(select(func.count()).select_from(LibraryUpload).where(
            LibraryUpload.uploader_id == user.id, LibraryUpload.status.in_(['awaiting_upload', 'queued', 'processing']),
            LibraryUpload.expires_at > utcnow()))
        if count >= 50: raise HTTPException(429, 'Finish your queued uploads before adding more documents.')
        job = LibraryUpload(id=payload.request_id, uploader_id=user.id, organization_key=settings.organization_key,
            filename=payload.filename, size_bytes=payload.size_bytes, sha256=payload.sha256,
            bucket=settings.bucket, region=settings.region, storage_key=f'library-staging/{payload.request_id}',
            store_id=settings.private_store_id, status='awaiting_upload', expires_at=utcnow() + timedelta(minutes=15))
        db.add(job)
        await db.flush()
        if payload.replaces_id:
            previous = await db.get(LegalReference, payload.replaces_id)
            if not previous or previous.organization_key != user.organization_key or previous.store_id != settings.private_store_id:
                raise HTTPException(404, 'The previous document was not found.')
        details = payload.details.model_dump() if payload.details else {'source_title': payload.filename, 'jurisdiction': '',
            'issue_types': [], 'source_version': '', 'provision': '', 'source_type': 'law', 'fictional': False}
        reference = LegalReference(id=job.id, upload_id=job.id, organization_key=settings.organization_key,
            store_id=job.store_id, details=details, replaces_id=payload.replaces_id)
        db.add(reference)
        db.add(LegalReferenceEvent(reference_id=job.id, actor_id=user.id, revision=1, action='created', details=details))
    try: signed = await asyncio.to_thread(sign_upload, job)
    except Exception: raise HTTPException(503, 'Upload storage is temporarily unavailable.') from None
    # A repeated reservation may only shorten the original expiry; never extend it.
    signed['expires_at'] = aware(job.expires_at).isoformat()
    await db.commit()
    response.headers['Cache-Control'] = 'private, no-store'
    return {**summary(job), 'upload': signed}

@router.get('', summary='Recent private-library upload progress and receipts')
async def recent(response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
                 settings: LibrarySettings = Depends(get_library_settings)):
    require_access(user, settings)
    jobs = (await db.scalars(select(LibraryUpload).where(LibraryUpload.organization_key == settings.organization_key)
        .order_by(LibraryUpload.date_added.desc(), LibraryUpload.id.desc()).limit(50))).all()
    response.headers['Cache-Control'] = 'private, no-store'
    return [summary(job) for job in jobs]

@router.get('/{id}', summary='Read a private-library upload status')
async def status(id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
                 settings: LibrarySettings = Depends(get_library_settings)):
    job = await accessible_job(db, user, settings, id)
    response.headers['Cache-Control'] = 'private, no-store'
    return summary(job)

@router.post('/{id}/complete', status_code=202, summary='Verify staged file and queue background ingestion')
async def complete(id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
                   settings: LibrarySettings = Depends(get_library_settings)):
    job = await accessible_job(db, user, settings, id, lock=True)
    if job.status == 'awaiting_upload':
        if aware(job.expires_at) <= utcnow(): raise HTTPException(410, 'The upload expired. Select the document again.')
        try: valid = await asyncio.to_thread(verify_upload, job)
        except Exception: raise HTTPException(409, 'The upload has not finished. Try checking again.') from None
        if not valid: raise HTTPException(422, 'File size or checksum does not match the selected document.')
        job.status = 'queued'
        await db.commit()
    if job.status == 'queued': await asyncio.to_thread(wake_worker, settings, {"library_only": True})
    response.headers['Cache-Control'] = 'private, no-store'
    return summary(job)
