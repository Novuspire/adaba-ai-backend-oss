"""Deliver staged documents once. Ambiguous provider outcomes are never retried automatically."""
import asyncio
import codecs
import hashlib
import json
import tempfile
from datetime import timedelta
from pathlib import Path
import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import configure_mappers
from includes.utils.database import db_adapter, auto_discover_models
from library.models.uploads import LibraryUpload
from library.models.references import LegalReference
from library.metadata import provider_metadata
from library.router import utcnow
from library.settings import get_library_settings, MAX_FILE
from library.storage import s3, remove_staged
from triage.wake import wake_worker

class InvalidDocument(Exception): pass


def deliver(job, settings, client_factory=httpx.Client, metadata=None):
    # Download to a bounded temporary file, validate contents before any provider request.
    with tempfile.TemporaryFile() as file:
        digest = hashlib.sha256()
        count = 0
        decoder = codecs.getincrementaldecoder('utf-8')('strict')
        pdf = Path(job.filename).suffix.lower() == '.pdf'
        nonblank = False
        try:
            with s3(job.region) as client:
                result = client.get_object(Bucket=job.bucket, Key=job.storage_key)
                body = result['Body']
                try:
                    if result['ContentLength'] != job.size_bytes or result['ContentLength'] > MAX_FILE:
                        raise InvalidDocument()
                    for chunk in body.iter_chunks(chunk_size=1024 * 1024):
                        if not chunk: continue
                        count += len(chunk)
                        if count > MAX_FILE or count > job.size_bytes: raise InvalidDocument()
                        if count == len(chunk) and pdf and not chunk.startswith(b'%PDF-'): raise InvalidDocument()
                        if not pdf:
                            text = decoder.decode(chunk)
                            if '\0' in text: raise InvalidDocument()
                            nonblank = nonblank or bool(text.strip())
                        digest.update(chunk)
                        file.write(chunk)
                finally: body.close()
            if not pdf:
                last = decoder.decode(b'', final=True)
                nonblank = nonblank or bool(last.strip())
                if not nonblank: raise InvalidDocument()
            if count != job.size_bytes or digest.hexdigest() != job.sha256: raise InvalidDocument()
        except (InvalidDocument, UnicodeError): return 'failed', 'invalid_file', None
        except Exception: return 'failed', 'storage_unavailable', None
        file.seek(0)
        request = json.dumps({'ingest_options': {'vector_store': {'custom_llm_provider': 'bedrock',
            'vector_store_id': job.store_id, 'aws_region_name': settings.provider_region},
            **({'metadata': metadata} if metadata else {})}})
        try:
            # One HTTP attempt only. A timeout, malformed receipt or 5xx may have ingested the file.
            with client_factory(timeout=httpx.Timeout(180, connect=10), follow_redirects=False) as client:
                with client.stream('POST', settings.base_url.rstrip('/') + '/v1/rag/ingest',
                    headers={'Authorization': 'Bearer ' + settings.api_key.get_secret_value()},
                    data={'request': request}, files={'file': (job.filename, file, 'application/pdf' if pdf else 'text/plain')}) as response:
                    if response.status_code == 413: return 'failed', 'provider_limit', None
                    if response.status_code in {400, 401, 403, 404, 415, 422, 429}:
                        return 'failed', 'provider_rejected', None
                    if not 200 <= response.status_code < 300: return 'unconfirmed', 'unconfirmed', None
                    contents = bytearray()
                    for chunk in response.iter_bytes():
                        contents.extend(chunk)
                        if len(contents) > 65536: return 'unconfirmed', 'unconfirmed', None
                    data = json.loads(contents)
                    if (not isinstance(data, dict) or data.get('vector_store_id') != job.store_id or
                        not isinstance(data.get('id'), str) or not 1 <= len(data['id']) <= 200 or
                        not isinstance(data.get('file_id'), str) or not data['file_id']):
                        return 'unconfirmed', 'unconfirmed', None
                    return 'accepted', None, data['id'], data['file_id']
        except Exception: return 'unconfirmed', 'unconfirmed', None


async def run_once(sessions, settings):
    async with sessions() as db:
        # A crashed/expired worker could already have sent a file; never requeue it.
        await db.execute(update(LibraryUpload).where(LibraryUpload.status == 'processing',
            LibraryUpload.processing_at < utcnow() - timedelta(minutes=20)).values(status='unconfirmed', error_code='unconfirmed'))
        await db.execute(update(LibraryUpload).where(LibraryUpload.status == 'awaiting_upload',
            LibraryUpload.expires_at < utcnow()).values(status='failed', error_code='expired'))
        # Serialize claims per library. Multiple upload completions can wake the same
        # Lambda, but only one delivery at a time uses the provider and database.
        await db.scalar(select(LibraryUpload.id).where(LibraryUpload.organization_key == settings.organization_key)
            .order_by(LibraryUpload.date_added, LibraryUpload.id).limit(1).with_for_update())
        processing = await db.scalar(select(LibraryUpload.id).where(LibraryUpload.status == 'processing',
            LibraryUpload.organization_key == settings.organization_key).limit(1))
        if processing:
            await db.commit()
            return False
        job = await db.scalar(select(LibraryUpload).where(LibraryUpload.status == 'queued',
            LibraryUpload.organization_key == settings.organization_key).order_by(LibraryUpload.date_added, LibraryUpload.id)
            .with_for_update(skip_locked=True).limit(1))
        if job is None:
            await db.commit()
            return False
        job.status, job.processing_at = 'processing', utcnow()
        reference = await db.get(LegalReference, job.id)
        metadata = None
        if reference:
            try: metadata = provider_metadata(reference)
            except ValueError: pass
            reference.provider_metadata = metadata
        await db.commit()
    if (job.store_id, job.bucket, job.region) != (settings.private_store_id, settings.bucket, settings.region):
        result = ('failed', 'configuration_changed', None)
    else:
        result = await asyncio.to_thread(deliver, job, settings, metadata=metadata)
    async with sessions() as db:
        await db.execute(update(LibraryUpload).where(LibraryUpload.id == job.id,
            LibraryUpload.status == 'processing', LibraryUpload.processing_at == job.processing_at)
            .values(status=result[0], error_code=result[1], receipt_id=result[2]))
        if len(result) > 3:
            reference = await db.get(LegalReference, job.id)
            if reference: reference.provider_file_id = result[3]
        await db.commit()
    try: await asyncio.to_thread(remove_staged, job)
    except Exception: pass  # Private staging lifecycle is the cleanup safety net.
    return True


async def drain(remaining):
    settings = get_library_settings()
    if not settings.configured: return
    auto_discover_models()
    configure_mappers()
    try:
        while remaining() > 600:
            if not await run_once(db_adapter.session_factory, settings): return
        # The DB queue is durable; schedule another invocation for unfinished work.
        await asyncio.to_thread(wake_worker, settings, {"library_only": True})
    finally: await db_adapter.close()
