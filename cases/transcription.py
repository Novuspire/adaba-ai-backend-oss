"""Owner-bound recorded transcription. Audio goes directly to CFA's signed upload URL."""
from uuid import UUID
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit
import io
import wave
import hashlib
import httpx
from fastapi import APIRouter, Depends, HTTPException, Response, Request, Query
from includes.services import get_storage_service
from configs.storage import storage_settings
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from cases.consent import latest_consent, processing_allowed
from cases.models.transcription import TranscriptionJob, RecordingSession
from cases.models.cases import Case
from cases.models.triage import CaseConsent
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.models.users import User
from library.settings import get_library_settings

router = APIRouter(prefix='/transcriptions', tags=['Recorded transcription'])

async def provider(path, payload=None):
    settings = get_library_settings()
    key = settings.api_key.get_secret_value()
    if not key:
        raise HTTPException(503, 'Voice transcription is unavailable. You can type your story.')
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
            response = await client.request('GET' if payload is None else 'POST', settings.base_url.rstrip('/')+path,
                headers={'Authorization': 'Bearer '+key}, json=payload)
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, 'Transcription could not connect. Your existing story is safe. Please retry.') from None

async def owned(db, user, job_id):
    job = await db.scalar(select(TranscriptionJob).where(TranscriptionJob.id==job_id,
        TranscriptionJob.user_id==user.id).with_for_update())
    if not job:
        raise HTTPException(404, 'Recording was not found.')
    if job.case_id:
        case = await db.get(Case,job.case_id)
        if not case or case.user_id!=user.id:
            raise HTTPException(404, 'Recording was not found.')
    return job

@router.post('', status_code=201)
async def upload(request: Request, response: Response, recording_id: UUID, chunk_index: int = Query(ge=0, le=999), case_id: UUID | None = None, db=Depends(get_db), user=Depends(get_current_user)):
    consent = await latest_consent(db, user.id, case_id)
    if case_id is None or not processing_allowed(consent, "recordedTranscription", case_id=case_id):
        raise HTTPException(409, 'Please review the current consent before recording.')
    case = await db.get(Case, case_id)
    if case is not None and case.user_id != user.id:
        raise HTTPException(404, 'Report was not found.')
    case_id = case.id if case is not None else None
    await db.scalar(select(User).where(User.id==user.id).with_for_update())
    session = await db.get(RecordingSession, recording_id)
    if session and session.user_id != user.id:
        raise HTTPException(404, 'Recording was not found.')
    if session and session.consent_id != consent.id:
        previous = await db.get(CaseConsent, session.consent_id)
        if not processing_allowed(previous, "recordedTranscription", case_id=UUID(consent.acknowledgements["caseId"])):
            raise HTTPException(409, "This recording belongs to another report.")
    if session and session.section_count is not None:
        raise HTTPException(409, 'This recording has finished uploading.')
    active = await db.scalar(select(func.count(func.distinct(TranscriptionJob.recording_id))).select_from(TranscriptionJob).where(
        TranscriptionJob.user_id==user.id, TranscriptionJob.date_added >= datetime.now(timezone.utc)-timedelta(days=1), TranscriptionJob.status.in_(['saved','uploaded','starting','QUEUED','IN_PROGRESS'])))
    if active >= 5 and session is None:
        raise HTTPException(429, 'Please finish your existing recordings first.')
    audio=bytearray()
    async for chunk in request.stream():
        if len(audio)+len(chunk)>4*1024*1024:
            raise HTTPException(413, 'Please record up to two minutes at a time.')
        audio.extend(chunk)
    try:
        with wave.open(io.BytesIO(audio)) as recording:
            valid=(recording.getnchannels()==1 and recording.getsampwidth()==2 and
                recording.getframerate()==16000 and recording.getnframes()<=16000*120 and recording.getnframes()>0)
        if not valid:
            raise ValueError()
    except (wave.Error, EOFError, ValueError):
        raise HTTPException(422, 'Please upload a mono 16 kHz WAV recording of up to two minutes.') from None
    digest=hashlib.sha256(audio).hexdigest()
    existing=await db.scalar(select(TranscriptionJob).where(TranscriptionJob.user_id==user.id,
        TranscriptionJob.recording_id==recording_id, TranscriptionJob.chunk_index==chunk_index))
    if existing:
        if existing.sha256 != digest or (existing.case_id and case_id and existing.case_id != case_id):
            raise HTTPException(409, 'This recording section has already been saved with different content.')
        return {'id':str(existing.id)}
    bucket=storage_settings.evidence_bucket or storage_settings.default_bucket
    storage_key=f'testimony-recordings/{user.id}/{recording_id}/{chunk_index}.wav'
    saved=await get_storage_service().upload(storage_key, bytes(audio), bucket=bucket, content_type='audio/wav', is_public=False)
    if not saved.success:
        raise HTTPException(503, 'Your recording could not be saved. Please retry.')
    if session is None:
        session = RecordingSession(id=recording_id, user_id=user.id, consent_id=consent.id, case_id=case_id, status='uploading')
        db.add(session)
    job = TranscriptionJob(user_id=user.id, consent_id=consent.id, case_id=case_id,
        upload_id='', status='saved', recording_id=recording_id, chunk_index=chunk_index, storage_key=storage_key, bucket=bucket, sha256=digest)
    db.add(job)
    await db.commit()
    response.headers['Cache-Control']='private, no-store'
    return {'id':str(job.id)}

@router.post('/{job_id}/start')
async def start(job_id:UUID, response:Response, db=Depends(get_db), user=Depends(get_current_user)):
    job=await owned(db,user,job_id)
    response.headers['Cache-Control']='private, no-store'
    session = await db.get(RecordingSession, job.recording_id)
    if session:
        if session.section_count is None:
            raise HTTPException(409, 'Finish uploading the recording before transcribing.')
        from cases.recordings import wake_transcription
        await wake_transcription()
        return {'status': job.status}
    if job.provider_job_id:
        return {'status':job.status}
    if job.status!='uploaded':
        raise HTTPException(409, 'This recording is already being submitted. Please check its status.')
    job.status='starting'
    await db.commit()
    result=await provider('/transcribe/StartTranscriptionJob', {'upload_id':job.upload_id,'LanguageCode':'en-GB'})
    job.provider_job_id=result['job_id'];job.status=result['status']
    await db.commit()
    return {'status':job.status}

@router.get('/{job_id}')
async def status(job_id:UUID, response:Response, db=Depends(get_db), user=Depends(get_current_user)):
    job=await owned(db,user,job_id)
    response.headers['Cache-Control']='private, no-store'
    if await db.get(RecordingSession, job.recording_id):
        return {'status':job.status}
    if not job.provider_job_id:
        return {'status':job.status}
    result=await provider('/v1/audio/transcription-jobs/'+job.provider_job_id)
    job.status=result['status']
    await db.commit()
    return {'status':job.status}

@router.get('/{job_id}/result')
async def result(job_id:UUID, response:Response, db=Depends(get_db), user=Depends(get_current_user)):
    job=await owned(db,user,job_id)
    response.headers['Cache-Control']='private, no-store'
    if job.result is not None:
        return job.result
    if await db.get(RecordingSession, job.recording_id):
        raise HTTPException(409, 'Your transcript is still processing.')
    if not job.provider_job_id:
        raise HTTPException(409, 'Transcription has not started.')
    data=await provider('/v1/audio/transcription-jobs/'+job.provider_job_id+'/result')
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
                words.append({'text':alternative.get('content',''), 'confidence':confidence})
        except (KeyError, TypeError, ValueError):
            continue
    return {'text':text, 'words':words}


@router.get('/recordings/{recording_id}', summary='Read the saved sections of my recording')
async def recording(recording_id:UUID, response:Response, db=Depends(get_db), user=Depends(get_current_user)):
    session = await db.get(RecordingSession, recording_id)
    if session:
        if session.user_id != user.id:
            raise HTTPException(404, 'Recording was not found.')
        from cases.recordings import summary
        response.headers['Cache-Control']='private, no-store'
        return await summary(db, session)
    jobs=(await db.scalars(select(TranscriptionJob).where(TranscriptionJob.recording_id==recording_id,
        TranscriptionJob.user_id==user.id).order_by(TranscriptionJob.chunk_index))).all()
    if not jobs:
        raise HTTPException(404,'Recording was not found.')
    response.headers['Cache-Control']='private, no-store'
    return {'id':str(recording_id), 'sections':[{'id':str(job.id),'index':job.chunk_index,'status':job.status} for job in jobs]}

@router.get('/{job_id}/audio', summary='Listen to a saved section of my recording')
async def audio(job_id:UUID, db=Depends(get_db), user=Depends(get_current_user)):
    job=await owned(db,user,job_id)
    download=await get_storage_service().download(job.storage_key,bucket=job.bucket)
    if not download.success or download.content is None:
        raise HTTPException(503,'The recording could not be loaded. Please retry.')
    return Response(content=download.content,media_type='audio/wav',headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})


async def remove_recordings(db, *, case_id=None, user_id=None):
    conditions=[]
    if case_id is not None:
        conditions.append(TranscriptionJob.case_id==case_id)
    if user_id is not None:
        conditions.append(TranscriptionJob.user_id==user_id)
    if not conditions:
        raise ValueError('Recording deletion needs an owner or case')
    jobs=(await db.scalars(select(TranscriptionJob).where(*conditions).with_for_update())).all()
    sessions = (await db.scalars(select(RecordingSession).where(
        RecordingSession.case_id == case_id if case_id is not None else RecordingSession.user_id == user_id).with_for_update())).all()
    storage=get_storage_service()
    for job in jobs:
        result=await storage.delete(job.storage_key,bucket=job.bucket)
        if not result.success:
            raise HTTPException(503,'A saved recording could not be removed. Please retry deletion.')
        await db.delete(job)
    for session in sessions:
        await db.delete(session)
