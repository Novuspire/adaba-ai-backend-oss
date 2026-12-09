"""Seal complete recordings, recover drafts and apply reviewed text without replacing a story."""
import asyncio
from datetime import datetime, timezone
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from cases.models.cases import Case, CaseStatus
from cases.models.transcription import RecordingSession, TranscriptionJob
from cases.models.story import StoryRevision
from cases.consent import latest_consent, processing_allowed
from cases.models.triage import CaseConsent
from cases.reports import ReportDraftInput, save_report_record, load_report
from cases.story import record_story, primary_testimony, view_story, story_revisions
from cases.utils import default_case_no, compute_case_hash
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.models.users import User
from triage.wake import wake_worker
from configs.triage import get_triage_settings

router = APIRouter(prefix='/transcriptions/recordings', tags=['Recorded transcription'])


def now():
    return datetime.now(timezone.utc)


async def wake_transcription():
    await asyncio.to_thread(wake_worker, get_triage_settings(), {'transcription_only': True})


async def owned_recording(db, user, recording_id):
    row = await db.scalar(select(RecordingSession).where(RecordingSession.id == recording_id,
        RecordingSession.user_id == user.id).with_for_update())
    if row is None:
        raise HTTPException(404, 'Recording was not found.')
    return row


async def summary(db, row):
    case = await db.get(Case, row.case_id) if row.case_id else None
    href = (f'/survivor/reports/new/testimony?caseId={row.case_id}' if case and case.status == 'draft'
        else f'/survivor/cases/{row.case_id}?tab=testimony' if case else '/survivor/reports/new/testimony')
    sections = (await db.scalars(select(TranscriptionJob).where(TranscriptionJob.recording_id == row.id, TranscriptionJob.user_id == row.user_id).order_by(TranscriptionJob.chunk_index))).all()
    words = [word['confidence'] for job in sections if job.result for word in job.result.get('words', [])]
    return {'confidence': round(sum(words) / len(words) * 100) if words else None, 'sections': [{'id': str(job.id), 'index': job.chunk_index} for job in sections], 'id': str(row.id), 'case_id': str(row.case_id) if row.case_id else None,
        'status': row.status, 'transcript': row.transcript if row.status in ('ready', 'applied') else None,
        'ready_at': row.ready_at, 'created_at': row.date_added, 'href': href,
        'can_retry': row.status == 'failed' and row.error_code not in ('start_unconfirmed', 'no_speech'),
        'message': 'Your recording is saved. Transcription needs attention.' if row.status == 'failed' else ''}


@router.get('', summary='List my saved recordings and transcripts')
async def recordings(response: Response, case_id: UUID | None = None, db=Depends(get_db), user=Depends(get_current_user)):
    query = select(RecordingSession).where(RecordingSession.user_id == user.id,
        RecordingSession.section_count.is_not(None))
    if case_id:
        case = await db.get(Case, case_id)
        if not case or case.user_id != user.id:
            raise HTTPException(404, 'Case was not found.')
        query = query.where(RecordingSession.case_id == case_id)
    rows = (await db.scalars(query.order_by(RecordingSession.date_added.desc()).limit(50))).all()
    response.headers['Cache-Control'] = 'private, no-store'
    items = [await summary(db, row) for row in rows]
    if case_id:
        # Earlier releases stored audio sections without a RecordingSession. Keep them playable.
        legacy = (await db.scalars(select(TranscriptionJob).where(TranscriptionJob.case_id == case_id,
            TranscriptionJob.user_id == user.id, ~select(RecordingSession.id).where(
                RecordingSession.id == TranscriptionJob.recording_id).exists()).order_by(TranscriptionJob.chunk_index))).all()
        grouped = {}
        for job in legacy:
            grouped.setdefault(job.recording_id, []).append(job)
        for id, jobs in grouped.items():
            items.append({'id': str(id), 'case_id': str(case_id), 'status': 'applied', 'transcript': None,
                'confidence': None, 'ready_at': None, 'created_at': jobs[0].date_added,
                'href': f'/survivor/cases/{case_id}?tab=testimony', 'can_retry': False, 'message': '',
                'sections': [{'id': str(job.id), 'index': job.chunk_index} for job in jobs]})
    return {'items': items}


class CompleteRecording(BaseModel):
    time_zone: str = Field(default='UTC', max_length=80)
    section_count: int = Field(ge=1, le=1000)
    case_id: UUID
    draft: ReportDraftInput | None = None


@router.post('/{recording_id}/complete', summary='Confirm every section is saved and queue background transcription')
async def complete(recording_id: UUID, payload: CompleteRecording, response: Response,
                   db=Depends(get_db), user=Depends(get_current_user)):
    try:
        ZoneInfo(payload.time_zone)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, 'Choose a valid recording timezone.') from None
    await db.scalar(select(User).where(User.id == user.id).with_for_update())
    row = await owned_recording(db, user, recording_id)
    if row.section_count is not None:
        if row.section_count != payload.section_count or row.case_id != payload.case_id:
            raise HTTPException(409, 'This recording has already been saved for another draft.')
    else:
        consent = await latest_consent(db, user.id, payload.case_id)
        original_consent = await db.get(CaseConsent, row.consent_id)
        if not processing_allowed(consent, "recordedTranscription", case_id=payload.case_id) or not processing_allowed(
            original_consent, "recordedTranscription", case_id=payload.case_id
        ):
            raise HTTPException(409, 'Please review the current consent before transcribing.')
        jobs = (await db.scalars(select(TranscriptionJob).where(TranscriptionJob.recording_id == row.id,
            TranscriptionJob.user_id == user.id).order_by(TranscriptionJob.chunk_index).with_for_update())).all()
        if [job.chunk_index for job in jobs] != list(range(payload.section_count)):
            raise HTTPException(409, 'Your recording is still uploading. Please keep this page open.')
        if any(job.case_id and job.case_id != payload.case_id for job in jobs):
            raise HTTPException(409, 'This recording belongs to another case.')
        case = await load_report(db, payload.case_id)
        if case and (case.user_id != user.id or case.status == 'closed'):
            raise HTTPException(404, 'Case was not found.')
        if payload.draft:
            case = await save_report_record(payload.case_id, payload.draft, db, user)
        elif case is None:
            case = Case(id=payload.case_id, case_no=default_case_no(), user_id=user.id,
                organization_key=user.organization_key, status=CaseStatus.DRAFT, survivor_alias=user.survivor_alias,
                testimonies=[], evidences=[], documents=[], audit_logs=[])
            db.add(case)
            await db.flush()
        row.case_id, row.section_count, row.status = case.id, payload.section_count, 'queued'
        row.time_zone = payload.time_zone
        for job in jobs:
            job.case_id = case.id
            job.available_after = now()
        await db.commit()
    version = await db.scalar(select(StoryRevision.version).where(StoryRevision.case_id == row.case_id)
        .order_by(StoryRevision.version.desc()).limit(1)) or 0
    result = {**await summary(db, row), 'story_version': version}
    response.headers['Cache-Control'] = 'private, no-store'
    await wake_transcription()
    return result


@router.post('/{recording_id}/retry', summary='Retry a failed background transcription using the saved audio')
async def retry(recording_id: UUID, db=Depends(get_db), user=Depends(get_current_user)):
    row = await owned_recording(db, user, recording_id)
    if row.status != 'failed' or row.error_code == 'start_unconfirmed':
        raise HTTPException(409, 'This recording cannot be restarted automatically.')
    jobs = (await db.scalars(select(TranscriptionJob).where(TranscriptionJob.recording_id == row.id,
        TranscriptionJob.user_id == user.id).with_for_update())).all()
    if any(job.lease_until and (job.lease_until.replace(tzinfo=timezone.utc) if job.lease_until.tzinfo is None else job.lease_until) > now() for job in jobs):
        raise HTTPException(409, 'A transcription request is still finishing. Please retry shortly.')
    for job in jobs:
        if job.status != 'COMPLETED':
            # Explicit retry of a known failure can create a fresh provider upload.
            job.status, job.upload_id, job.provider_job_id = 'saved', '', None
            job.attempts, job.error_code, job.available_after = 0, None, now()
            job.lease_token = job.lease_until = None
    row.status, row.error_code = 'queued', None
    await db.commit()
    await wake_transcription()
    return await summary(db, row)


class ApplyTranscript(BaseModel):
    expected_version: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=30000)
    base_text: str | None = Field(default=None, max_length=30000)


@router.post('/{recording_id}/apply', summary='Append my reviewed transcript as a private story draft')
async def apply(recording_id: UUID, payload: ApplyTranscript, db=Depends(get_db), user=Depends(get_current_user)):
    await db.scalar(select(User).where(User.id == user.id).with_for_update())
    identity = await db.get(RecordingSession, recording_id)
    if not identity or identity.user_id != user.id or not identity.case_id:
        raise HTTPException(404, 'Recording was not found.')
    case = await load_report(db, identity.case_id)
    if not case or case.user_id != user.id or case.status == 'closed':
        raise HTTPException(404, 'Case was not found.')
    row = await owned_recording(db, user, recording_id)
    if row.applied_at:
        return {'recording': await summary(db, row), 'story': await view_story(db, case, True)}
    if row.status != 'ready':
        raise HTTPException(409, 'Your transcript is not ready yet.')
    versions = await story_revisions(db, case.id)
    if payload.expected_version != (versions[0].version if versions else 0):
        raise HTTPException(409, 'Your story changed in another window. Reload before adding the transcript; your edits are still here.')
    primary = primary_testimony(case)
    base = payload.base_text if payload.base_text is not None else versions[0].text if versions else primary.text if primary else ''
    combined = '\n\n'.join(part.strip() for part in [base or '', payload.text] if part.strip())
    if len(combined) > 30000 or '\x00' in combined:
        raise HTTPException(422, 'This addition is too long for one story update. Please shorten it before saving.')
    await record_story(db, case, combined, False, 'addition', recorded_at=row.date_added, recorded_timezone=row.time_zone)
    if case.status == 'draft':
        from cases.models.cases import Testimony
        if primary:
            primary.text = combined
            primary.additional_context = {**(primary.additional_context or {}), 'story_confirmed': False}
        else:
            case.testimonies.append(Testimony(user_id=user.id, text=combined,
                additional_context={'recording_ids': [str(row.id)], 'story_confirmed': False}))
        case.case_hash = compute_case_hash(case)
    row.status, row.applied_at = 'applied', now()
    if case.status == 'draft':
        case.last_updated = now()
    await db.commit()
    return {'recording': await summary(db, row), 'story': await view_story(db, case, True)}


async def annotate_cases(db, cases):
    if not cases:
        return
    rows=(await db.execute(select(RecordingSession.case_id, RecordingSession.status).where(
        RecordingSession.case_id.in_([case.id for case in cases]), RecordingSession.status.in_(['queued', 'processing', 'ready', 'failed'])))).all()
    states={}
    priority={'pending':1, 'failed':2, 'ready':3}
    for case_id,status in rows:
        value='pending' if status in ('queued','processing') else status
        if priority[value]>priority.get(states.get(case_id),0):
            states[case_id]=value
    for case in cases:
        case.transcription_status=states.get(case.id)
