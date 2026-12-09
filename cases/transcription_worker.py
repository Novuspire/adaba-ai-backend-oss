"""Durable transcription stages. Browser requests only upload, seal and review recordings."""
import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from uuid import uuid4
import httpx
from sqlalchemy import and_, or_, select, update, func
from sqlalchemy.orm import configure_mappers
from includes.utils.database import db_adapter, auto_discover_models
from includes.services import get_storage_service
from cases.models.transcription import TranscriptionJob, RecordingSession
from cases.models.cases import Case
from cases.models.triage import CaseConsent
from library.settings import get_library_settings


class ProviderFailure(Exception):
    def __init__(self, code='provider_unavailable', not_found=False):
        self.code, self.not_found = code, not_found


def now():
    return datetime.now(timezone.utc)


async def provider(path, payload=None):
    settings = get_library_settings()
    if not settings.api_key.get_secret_value():
        raise ProviderFailure('configuration_missing')
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
            response = await client.request('GET' if payload is None else 'POST', settings.base_url.rstrip('/') + path,
                headers={'Authorization': 'Bearer ' + settings.api_key.get_secret_value()}, json=payload)
            response.raise_for_status()
            return response.json()
    except httpx.HTTPStatusError as error:
        raise ProviderFailure('provider_rejected' if error.response.status_code in (401, 403, 422) else 'provider_unavailable',
            not_found=error.response.status_code == 404) from None
    except (httpx.HTTPError, ValueError):
        raise ProviderFailure() from None


def normalize(data):
    results = data.get('results', {})
    text = ' '.join(item.get('transcript', '') for item in results.get('transcripts', []))
    words = []
    for item in results.get('items', []):
        if item.get('type') != 'pronunciation':
            continue
        alternative = (item.get('alternatives') or [{}])[0]
        try:
            confidence = float(alternative['confidence'])
            if 0 <= confidence <= 1:
                words.append({'text': alternative.get('content', ''), 'confidence': confidence})
        except (KeyError, TypeError, ValueError):
            continue
    return {'text': text, 'words': words}


async def upload_to_provider(job):
    downloaded = await get_storage_service().download(job.storage_key, bucket=job.bucket)
    if not downloaded.success or downloaded.content is None:
        raise ProviderFailure('storage_unavailable')
    if hashlib.sha256(downloaded.content).hexdigest() != job.sha256:
        raise ProviderFailure('storage_invalid')
    result = await provider('/v1/audio/uploads', {'filename': 'recording.wav', 'content_type': 'audio/wav',
        'content_length': len(downloaded.content)})
    url = urlsplit(result['upload_url'])
    if url.scheme != 'https' or not url.hostname or not url.hostname.endswith('.amazonaws.com'):
        raise ProviderFailure('provider_rejected')
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
            response = await client.put(result['upload_url'], content=downloaded.content, headers=result['headers'])
            response.raise_for_status()
    except httpx.HTTPError:
        raise ProviderFailure() from None
    return result['upload_id']


async def claim(session_factory):
    at = now()
    eligible = and_(TranscriptionJob.status.not_in(['COMPLETED', 'FAILED']),
        or_(TranscriptionJob.available_after.is_(None), TranscriptionJob.available_after <= at),
        or_(TranscriptionJob.lease_until.is_(None), TranscriptionJob.lease_until <= at))
    async with session_factory() as db:
        candidate = await db.scalar(select(TranscriptionJob.id).join(RecordingSession,
            and_(RecordingSession.id == TranscriptionJob.recording_id, RecordingSession.user_id == TranscriptionJob.user_id))
            .where(RecordingSession.status.in_(['queued', 'processing']), eligible)
            .order_by(TranscriptionJob.available_after, TranscriptionJob.date_added, TranscriptionJob.chunk_index).limit(1))
        if candidate is None:
            return None
        token = str(uuid4())
        claimed = await db.scalar(update(TranscriptionJob).where(TranscriptionJob.id == candidate, eligible)
            .values(lease_token=token, lease_until=at + timedelta(minutes=3)).returning(TranscriptionJob.id))
        await db.commit()
        return (claimed, token) if claimed else None


async def run_once(session_factory):
    claimed = await claim(session_factory)
    if not claimed:
        return False
    job_id, token = claimed
    async with session_factory() as db:
        job = await db.get(TranscriptionJob, job_id)
        if job is None or job.lease_token != token:
            return True
        session = await db.get(RecordingSession, job.recording_id)
        consent = await db.get(CaseConsent, job.consent_id)
        case = await db.get(Case, job.case_id) if job.case_id else None
        if not session or not consent or not consent.acknowledgements.get('recordedTranscription') or not case or case.user_id != job.user_id or case.status == 'closed':
            error = ProviderFailure('recording_unavailable')
        else:
            error = None
        stage = job.status
        try:
            if error:
                raise error
            result = None
            provider_id = job.provider_job_id
            if stage == 'saved':
                upload_id = await upload_to_provider(job)
                stage = 'uploaded'
            elif stage == 'uploaded':
                # Persist intent before the provider call. Recovery only queries the known upload ID.
                changed = await db.scalar(update(TranscriptionJob).where(TranscriptionJob.id == job_id,
                    TranscriptionJob.lease_token == token).values(status='starting').returning(TranscriptionJob.id))
                if not changed:
                    return True
                await db.commit()
                receipt = await provider('/transcribe/StartTranscriptionJob', {'upload_id': job.upload_id, 'LanguageCode': 'en-GB'})
                provider_id, stage = receipt['job_id'], receipt['status']
                upload_id = job.upload_id
            else:
                # CFA names jobs after their team-owned upload. If an ambiguous start cannot be
                # recovered, retain the audio and request attention, never submit a duplicate start.
                provider_id = job.provider_job_id or job.upload_id
                receipt = await provider('/v1/audio/transcription-jobs/' + provider_id)
                stage, upload_id = receipt['status'], job.upload_id
            if stage == 'FAILED':
                raise ProviderFailure('transcription_failed')
            if stage == 'COMPLETED':
                result = normalize(await provider('/v1/audio/transcription-jobs/' + provider_id + '/result'))
            async with session_factory() as commit:
                # Match the retry/apply lock order: recording first, then its section.
                group = await commit.scalar(select(RecordingSession).where(RecordingSession.id == job.recording_id).with_for_update())
                current = await commit.scalar(select(TranscriptionJob).where(TranscriptionJob.id == job_id,
                    TranscriptionJob.lease_token == token, TranscriptionJob.lease_until > now()).with_for_update())
                if current is None:
                    return True
                current.status, current.upload_id, current.provider_job_id = stage, upload_id, provider_id
                current.result, current.attempts, current.error_code = result, 0, None
                current.available_after = now() + timedelta(seconds=5) if stage in ('QUEUED', 'IN_PROGRESS', 'starting') else now()
                current.lease_token = current.lease_until = None
                if group and group.status in ('queued', 'processing'):
                    group.status = 'processing'
                await commit.commit()
            await finish(session_factory, job.recording_id)
        except Exception as failure:
            code = failure.code if isinstance(failure, ProviderFailure) else 'invalid_provider_response'
            async with session_factory() as commit:
                group = await commit.scalar(select(RecordingSession).where(RecordingSession.id == job.recording_id).with_for_update())
                current = await commit.scalar(select(TranscriptionJob).where(TranscriptionJob.id == job_id,
                    TranscriptionJob.lease_token == token).with_for_update())
                if current:
                    current.attempts += 1
                    terminal = code in ('configuration_missing', 'provider_rejected', 'transcription_failed', 'recording_unavailable', 'invalid_provider_response', 'storage_invalid') or current.attempts >= 5
                    if terminal:
                        if current.status == 'starting' and not current.provider_job_id:
                            code = 'start_unconfirmed'
                        current.status = 'FAILED'
                        if group:
                            group.status, group.error_code = 'failed', code
                    current.error_code = code
                    current.available_after = now() + timedelta(seconds=min(300, 30 * current.attempts))
                    current.lease_until = current.lease_token = None
                    await commit.commit()
    return True


async def finish(session_factory, recording_id):
    async with session_factory() as db:
        group = await db.scalar(select(RecordingSession).where(RecordingSession.id == recording_id).with_for_update())
        if not group or group.status not in ('queued', 'processing'):
            return
        jobs = (await db.scalars(select(TranscriptionJob).where(TranscriptionJob.recording_id == group.id,
            TranscriptionJob.user_id == group.user_id).order_by(TranscriptionJob.chunk_index))).all()
        if len(jobs) != group.section_count or any(job.status != 'COMPLETED' or job.result is None for job in jobs):
            return
        group.transcript = '\n\n'.join(job.result['text'].strip() for job in jobs if job.result['text'].strip())
        if not group.transcript:
            group.status, group.error_code = 'failed', 'no_speech'
        else:
            group.status, group.ready_at = 'ready', now()
        await db.commit()


async def next_delay(session_factory):
    async with session_factory() as db:
        jobs = (await db.scalars(select(TranscriptionJob).join(RecordingSession,
            RecordingSession.id == TranscriptionJob.recording_id).where(
                RecordingSession.status.in_(['queued', 'processing']), TranscriptionJob.status.not_in(['COMPLETED', 'FAILED'])))).all()
        if not jobs:
            return None
        def aware(value):
            return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value
        due = [max(aware(job.available_after) or now(), aware(job.lease_until) or now()) for job in jobs]
        return max(0, (min(due) - now()).total_seconds())


async def drain(session_factory, remaining=lambda: 300):
    # Recover completion if a worker died after saving the final section result.
    async with session_factory() as db:
        pending = list((await db.scalars(select(RecordingSession.id).where(
            RecordingSession.status.in_(['queued', 'processing'])))).all())
    for recording_id in pending:
        await finish(session_factory, recording_id)
    while remaining() > 65:
        if await run_once(session_factory):
            continue
        delay = await next_delay(session_factory)
        if delay is None:
            return False
        await asyncio.sleep(min(max(delay, 0.1), 5))
    return await next_delay(session_factory) is not None


async def run(remaining):
    auto_discover_models()
    configure_mappers()
    try:
        unfinished = await drain(db_adapter.session_factory, remaining)
        if unfinished:
            from cases.recordings import wake_transcription
            await wake_transcription()
    finally:
        await db_adapter.close()


async def local_main(once=False, drain_only=False):
    auto_discover_models()
    configure_mappers()
    try:
        if once:
            return await run_once(db_adapter.session_factory)
        while True:
            await drain(db_adapter.session_factory, remaining=lambda: float('inf'))
            if drain_only:
                return
            await asyncio.sleep(2)
    finally:
        await db_adapter.close()


if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser(description='Process saved recordings independently of the browser')
    parser.add_argument('--once',action='store_true')
    parser.add_argument('--drain',action='store_true')
    args=parser.parse_args()
    asyncio.run(local_main(args.once,args.drain))
