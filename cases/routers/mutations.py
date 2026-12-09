import asyncio
from datetime import datetime, timedelta, timezone
import json
import hashlib
from pathlib import PurePath
import mimetypes
from typing import Any, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from assets.models.assets import Asset
from cases.models.cases import (
    Case,
    CaseDocument,
    CaseEvidence,
    CaseEvidenceStatus,
    CaseEvidenceVariant,
    CaseStatus,
    Testimony,
)
from cases.schemas import (
    CaseDeleteConfirmRequest,
    CaseDeleteConfirmResponse,
    CaseDeleteInitiateResponse,
    CaseEvidenceResponse,
    CaseResponse,
    EvidenceDeleteResponse,
    TestimonyDeleteResponse,
    TestimonyResponse,
)
from cases.consent import latest_consent
from configs.triage import get_triage_settings
from triage.queue import enqueue_submission
from triage.wake import wake_worker
from cases.utils import generate_case_no, update_case_hash_in_db
from configs.email import email_settings
from configs.storage import storage_settings
from includes.services import get_storage_service
from includes.services.messaging.email import get_email_service, render_email
from includes.utils.database import get_db
from includes.utils.security import generate_numeric_otp
from system.models.audit import AuditAction
from system.services.audit import log_audit_event
from users.dependencies import get_current_user
from users.models.auth import OneTimePassword, OTPPurpose
from users.models.users import User
from users.identity import account_display_name

router = APIRouter(prefix="/cases", tags=["Cases - Mutations"])


async def require_editable_draft(db: AsyncSession, case_id: UUID, user: User):
    case = await db.scalar(select(Case).where(Case.id == case_id, Case.user_id == user.id).with_for_update())
    if case is None:
        raise HTTPException(status_code=404, detail="Report was not found.")
    if case.status != CaseStatus.DRAFT:
        raise HTTPException(status_code=409, detail="Only draft reports can be edited here.")
    if await latest_consent(db, user.id) is None:
        raise HTTPException(status_code=409, detail="Please accept the current case consent before editing a report.")
    return case


@router.post(
    "",
    response_model=CaseResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new case with initial testimony media",
    description=(
        "Submits a new legal case along with its initial testimony media file (image, video, "
        "audio, or document), platform origin, and event date."
    ),
)
async def create_case(
    media: UploadFile = File(
        ...,
        description="Required testimony media file (evidence, screenshot, video, audio, etc.)",
    ),
    platform: str = Form(
        ...,
        min_length=1,
        max_length=255,
        description="Required platform name where the event occurred or was reported (e.g. Twitter/X, WhatsApp, Instagram)",
    ),
    date: datetime = Form(
        ...,
        description="Required date and time of the incident or post (ISO 8601 format)",
    ),
    text: Optional[str] = Form(
        None,
        description="Optional detailed testimony text or narrative description",
    ),
    additional_context: Optional[str] = Form(
        None,
        description="Optional additional context (plain text or JSON string)",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CaseResponse:
    if await latest_consent(db, current_user.id) is None:
        raise HTTPException(status_code=409, detail="Please accept the current case consent before creating a report.")
    file_bytes = await media.read()
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The uploaded testimony media file is empty.",
        )

    original_filename = media.filename or "testimony_media"
    mime_type = (
        media.content_type
        or mimetypes.guess_type(original_filename)[0]
        or "application/octet-stream"
    )

    parsed_context: dict[str, Any] = {}
    if additional_context:
        try:
            parsed_json = json.loads(additional_context)
            if isinstance(parsed_json, dict):
                parsed_context = parsed_json
            else:
                parsed_context = {"raw_context": parsed_json}
        except json.JSONDecodeError, TypeError:
            parsed_context = {"text": additional_context}

    case_id = uuid4()
    asset_id = uuid4()
    storage_key = f"cases/{case_id}/testimony/{asset_id}_{original_filename}"

    storage_service = get_storage_service()
    upload_res = await storage_service.upload(
        key=storage_key,
        data=file_bytes,
        content_type=mime_type,
        is_public=False,
        metadata={
            "original_filename": original_filename,
            "case_id": str(case_id),
            "platform": platform,
            "user_id": str(current_user.id),
        },
    )

    if not upload_res.success:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to store media file: {upload_res.error}",
        )

    asset = Asset(
        id=asset_id,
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

    max_retries = 5
    case = None
    for attempt in range(max_retries):
        try:
            db.add(asset)
            await db.flush()

            case_no = await generate_case_no(db)

            case = Case(
                id=case_id,
                case_no=case_no,
                status=CaseStatus.DRAFT,
                action_needed=False,
                user_id=current_user.id,
                organization_key=current_user.organization_key,
                survivor_alias=current_user.survivor_alias,
                audit_logs=[
                    {
                        "action": "case_draft_created",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "actor": str(current_user.id),
                        "actor_email": current_user.email,
                        "details": f"Case draft created by {current_user.email} with initial testimony from platform '{platform}'",
                    }
                ],
            )
            db.add(case)
            await db.flush()

            testimony = Testimony(
                case_id=case.id,
                user_id=current_user.id,
                media_id=asset.id,
                platform=platform,
                date=date,
                text=text,
                additional_context=parsed_context,
            )
            db.add(testimony)
            await db.commit()
            break
        except IntegrityError:
            await db.rollback()
            if attempt == max_retries - 1:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Could not allocate a unique case number due to concurrent requests. Please try again.",
                )

    if not case:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create case. Please try again.",
        )

    await update_case_hash_in_db(case.id, db)

    await log_audit_event(
        db,
        action=AuditAction.CREATE,
        resource_type="case",
        resource_id=case.id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Case draft '{case.case_no}' created by {current_user.email}",
        details={"case_no": case.case_no, "platform": platform},
    )
    await db.commit()

    query = (
        select(Case)
        .where(Case.id == case.id)
        .options(
            selectinload(Case.testimonies).selectinload(Testimony.media),
            selectinload(Case.evidences).selectinload(CaseEvidence.media),
            selectinload(Case.documents).selectinload(CaseDocument.media),
        )
    )
    result = await db.execute(query)
    saved_case = result.scalar_one()

    return CaseResponse.model_validate(saved_case)


@router.post(
    "/{case_id}/submit",
    response_model=CaseResponse,
    summary="Submit a draft case",
    description=(
        "Submits the authenticated survivor's saved draft after current consent. Evidence upload "
        "is optional. Submission records the consent receipt and makes the report available to "
        "organization intake. If triage is explicitly enabled for this survivor, it also queues "
        "a versioned, asynchronous assessment job; the response does not wait for an AI result. "
        "A repeated submission of an already submitted case is idempotent."
    ),
)
async def submit_case(
    case_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CaseResponse:
    query = (
        select(Case)
        .where(Case.id == case_id, Case.user_id == current_user.id)
        .with_for_update()
        .options(
            selectinload(Case.testimonies).selectinload(Testimony.media),
            selectinload(Case.evidences).selectinload(CaseEvidence.media),
            selectinload(Case.documents).selectinload(CaseDocument.media),
        )
    )
    res = await db.execute(query)
    case = res.scalar_one_or_none()

    if case is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Case with ID '{case_id}' was not found.",
        )

    if case.status == CaseStatus.SUBMITTED:
        return CaseResponse.model_validate(case)

    if case.status != CaseStatus.DRAFT:
        raise HTTPException(status_code=409, detail="Only draft cases can be submitted.")

    from cases.story import story_revisions, primary_testimony
    revisions = await story_revisions(db, case.id)
    primary = primary_testimony(case)
    if not primary or not (primary.text or '').strip():
        from cases.models.transcription import RecordingSession
        recording = await db.scalar(select(RecordingSession.id).where(
            RecordingSession.case_id == case.id, RecordingSession.user_id == current_user.id).limit(1))
        if recording:
            raise HTTPException(409, "Please review and confirm your transcript before submitting.")
    if revisions and (not revisions[0].confirmed or not primary or revisions[0].text != primary.text):
        raise HTTPException(409, "Please review and confirm your story before submitting.")
    consent = await latest_consent(db, current_user.id, case.id)
    if consent is None:
        raise HTTPException(status_code=409, detail="Please accept the current case consent before submitting.")
    case.submission_consent_id = consent.id
    case.status = CaseStatus.SUBMITTED
    case.submitted_at = datetime.now(timezone.utc)

    audit_logs = list(case.audit_logs)
    audit_logs.append(
        {
            "action": "case_submitted",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "actor": str(current_user.id),
            "actor_email": current_user.email,
            "details": f"Case submitted for legal review by {current_user.email}",
        }
    )
    case.audit_logs = audit_logs

    await log_audit_event(
        db,
        action=AuditAction.SUBMIT,
        resource_type="case",
        resource_id=case.id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Case '{case.case_no}' submitted for review",
        details={"case_no": case.case_no},
    )

    settings = get_triage_settings()
    job = await enqueue_submission(db, case, settings)
    queued = job is not None and job.status == "queued"
    from mailer.service import enqueue
    await enqueue(db, case, case.user_id, 'submitted', f'submitted:{case.id}')
    from cases.intake import notify_urgent_intake, SurvivorIntake
    if SurvivorIntake.model_validate(case.survivor_intake or {}).immediate_concern == 'yes':
        await notify_urgent_intake(db, case, current_user)
    else:
        staff = (await db.scalars(select(User).where(User.role=='organisation', User.organization_key==case.organization_key))).all()
        for member in staff:
            await enqueue(db, case, member.id, 'incoming', f'incoming:{case.id}:{member.id}')
    await db.commit()
    from mailer.service import wake
    await wake()
    if queued:
        await asyncio.to_thread(wake_worker, settings)

    return CaseResponse.model_validate(case)


@router.post(
    "/{case_id}/evidences",
    response_model=CaseEvidenceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add evidence to a case",
    description=(
        "Attaches an optional file or URL to the authenticated survivor's case, with a written "
        "context note if available. Files are limited to 10 MB. This endpoint does not require "
        "evidence to exist before report submission. Adding evidence after submission does not "
        "silently change an existing assessment snapshot; staff must request reprocessing."
    ),
)
async def add_case_evidence(
    case_id: UUID,
    file: Optional[UploadFile] = File(
        None,
        description="Optional evidence media file (image, video, audio, or document)",
    ),
    link: Optional[str] = Form(
        None,
        description="Optional web URL or link to external evidence (e.g. social post, online drive)",
    ),
    context: Optional[str] = Form(
        None,
        max_length=1000,
        description="Optional explanation, transcription, or context note for this evidence",
    ),
    variant: Optional[CaseEvidenceVariant] = Form(
        None,
        description="Optional explicit evidence variant (e.g. 'image', 'video', 'audio', 'document', 'link')",
    ),
    client_id: Optional[UUID] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CaseEvidenceResponse:
    # 1. Verify case ownership
    case_query = select(Case).where(Case.id == case_id, Case.user_id == current_user.id).with_for_update()
    case_res = await db.execute(case_query)
    case = case_res.scalar_one_or_none()

    if case is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Case with ID '{case_id}' was not found.",
        )

    if case.status in {CaseStatus.CLOSED, CaseStatus.COURT_READY}:
        raise HTTPException(status_code=409, detail="Evidence cannot be added in this case state.")
    if await latest_consent(db, current_user.id) is None:
        raise HTTPException(status_code=409, detail="Current consent is required before adding evidence.")
    if link:
        from urllib.parse import urlsplit
        parsed = urlsplit(link)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise HTTPException(status_code=422, detail="Enter a valid web link.")
    file_bytes = await file.read(10 * 1024 * 1024 + 1) if file else b""
    if len(file_bytes) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Choose an evidence file up to 10 MB.")
    request_hash = hashlib.sha256(json.dumps({"link": link, "context": context, "variant": variant,
        "filename": file.filename if file else None, "mime_type": file.content_type if file else None,
        "file_hash": hashlib.sha256(file_bytes).hexdigest()}, sort_keys=True).encode()).hexdigest()
    if client_id:
        existing = await db.scalar(select(CaseEvidence).where(CaseEvidence.id == client_id).options(selectinload(CaseEvidence.media)))
        if existing:
            if existing.case_id != case.id or existing.upload_request_hash != request_hash:
                raise HTTPException(status_code=409, detail="This evidence retry does not match the saved item.")
            return CaseEvidenceResponse.model_validate(existing)

    if file is None and not link and not context:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You must provide at least an evidence file, link, or contextual description.",
        )

    asset: Optional[Asset] = None
    final_variant: CaseEvidenceVariant

    if file is not None:
        if not file_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The uploaded evidence file is empty.",
            )

        original_filename = PurePath((file.filename or "evidence_file").replace("\\", "/")).name
        mime_type = (
            file.content_type
            or mimetypes.guess_type(original_filename)[0]
            or "application/octet-stream"
        )

        if variant:
            final_variant = variant
        elif mime_type.startswith("image/"):
            final_variant = CaseEvidenceVariant.IMAGE
        elif mime_type.startswith("video/"):
            final_variant = CaseEvidenceVariant.VIDEO
        elif mime_type.startswith("audio/"):
            final_variant = CaseEvidenceVariant.AUDIO
        else:
            final_variant = CaseEvidenceVariant.DOCUMENT

        evidence_id = client_id or uuid4()
        storage_key = f"cases/{case_id}/evidence/{evidence_id}_{original_filename}"
        storage_service = get_storage_service()

        upload_res = await storage_service.upload(
            key=storage_key,
            data=file_bytes,
            bucket=storage_settings.evidence_bucket,
            content_type=mime_type,
            is_public=False,
            metadata={
                "case_id": str(case_id),
                "original_filename": original_filename,
            },
        )

        if not upload_res.success:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Could not store the evidence file. Please try again.",
            )

        asset = Asset(
            original_filename=original_filename,
            mime_type=mime_type,
            size_bytes=len(file_bytes),
            checksum=upload_res.checksum,
            provider=upload_res.provider,
            bucket=upload_res.bucket,
            storage_key=upload_res.storage_key,
            url=None if storage_settings.evidence_bucket else upload_res.url,
            is_public=False,
            storage_metadata=upload_res.raw_response or {},
        )
        db.add(asset)
        await db.flush()
    else:
        final_variant = variant or CaseEvidenceVariant.LINK

    evidence = CaseEvidence(
        id=client_id or uuid4(),
        upload_request_hash=request_hash,
        context=context,
        variant=final_variant,
        link=link,
        status=CaseEvidenceStatus.UNDER_REVIEW,
        case_id=case.id,
        media_id=asset.id if asset else None,
    )
    db.add(evidence)

    await db.refresh(case, attribute_names=["status"], with_for_update=True)
    if case.status == CaseStatus.EVIDENCE_VERIFIED:
        case.status = CaseStatus.LAWYER_ASSIGNED

    audit_logs = list(case.audit_logs)
    audit_logs.append(
        {
            "action": "evidence_added",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "actor": str(current_user.id),
            "actor_email": current_user.email,
            "details": f"Added evidence ({final_variant}) to case {case_id}",
        }
    )
    case.audit_logs = audit_logs

    await log_audit_event(
        db,
        action=AuditAction.CREATE,
        resource_type="case_evidence",
        resource_id=evidence.id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Added evidence ({final_variant}) to case {case_id}",
        details={"case_id": str(case_id), "variant": str(final_variant)},
    )

    await db.commit()

    await update_case_hash_in_db(case_id, db)

    ev_query = (
        select(CaseEvidence)
        .where(CaseEvidence.id == evidence.id)
        .options(selectinload(CaseEvidence.media))
    )
    ev_res = await db.execute(ev_query)
    saved_evidence = ev_res.scalar_one()

    return CaseEvidenceResponse.model_validate(saved_evidence)


@router.delete(
    "/{case_id}/evidences/{evidence_id}",
    response_model=EvidenceDeleteResponse,
    summary="Delete evidence from a case",
    description="Deletes a specific evidence record and cleans up associated stored media assets.",
)
async def delete_case_evidence(
    case_id: UUID,
    evidence_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> EvidenceDeleteResponse:
    await require_editable_draft(db, case_id, current_user)
    query = (
        select(CaseEvidence)
        .join(Case, CaseEvidence.case_id == Case.id)
        .where(
            Case.id == case_id,
            Case.user_id == current_user.id,
            CaseEvidence.id == evidence_id,
        )
        .options(selectinload(CaseEvidence.media))
    )
    res = await db.execute(query)
    evidence = res.scalar_one_or_none()

    if evidence is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Evidence with ID '{evidence_id}' was not found for this case.",
        )

    if evidence.media:
        try:
            storage_service = get_storage_service()
            await storage_service.delete(
                key=evidence.media.storage_key,
                bucket=evidence.media.bucket,
            )
        except Exception:
            pass  # continue deletion even if remote blob is already missing
        await db.delete(evidence.media)

    await db.delete(evidence)

    case_res = await db.execute(select(Case).where(Case.id == case_id))
    case = case_res.scalar_one_or_none()
    if case:
        audit_logs = list(case.audit_logs)
        audit_logs.append(
            {
                "action": "evidence_deleted",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "actor": str(current_user.id),
                "actor_email": current_user.email,
                "details": f"Deleted evidence record {evidence_id}",
            }
        )
        case.audit_logs = audit_logs

    await log_audit_event(
        db,
        action=AuditAction.DELETE,
        resource_type="case_evidence",
        resource_id=evidence_id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Deleted evidence {evidence_id} from case {case_id}",
        details={"case_id": str(case_id)},
    )

    await db.commit()

    await update_case_hash_in_db(case_id, db)

    return EvidenceDeleteResponse(
        message="Evidence successfully deleted.",
        evidence_id=evidence_id,
        case_id=case_id,
    )


class DraftEvidenceContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    context: str = Field(max_length=1000)
    expected_context: str = Field(max_length=1000)


@router.patch("/{case_id}/evidences/{evidence_id}", response_model=CaseEvidenceResponse,
    summary="Save evidence context in my draft report",
    description="Owner and current consent only; submitted reports cannot be changed here. Compares the previously saved context to prevent another window's edits being overwritten. Does not submit the report or change its evidence file.")
async def update_draft_evidence_context(case_id: UUID, evidence_id: UUID, payload: DraftEvidenceContext,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    await require_editable_draft(db, case_id, current_user)
    evidence = await db.scalar(select(CaseEvidence).where(CaseEvidence.case_id == case_id,
        CaseEvidence.id == evidence_id).options(selectinload(CaseEvidence.media)))
    if evidence is None:
        raise HTTPException(404, "Evidence was not found in this report.")
    if (evidence.context or "") != payload.expected_context:
        if (evidence.context or "") == payload.context:
            return CaseEvidenceResponse.model_validate(evidence)
        raise HTTPException(409, "This evidence context changed in another window. Your text is still here; reload before replacing it.")
    evidence.context = payload.context
    await log_audit_event(db, action=AuditAction.UPDATE, resource_type="case_evidence", resource_id=evidence.id,
        actor_id=current_user.id, actor_email=current_user.email, description="Draft evidence context saved", details={"case_id": str(case_id)})
    await db.commit()
    await update_case_hash_in_db(case_id, db)
    return CaseEvidenceResponse.model_validate(evidence)


@router.post(
    "/{case_id}/testimonies",
    response_model=TestimonyResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a testimony to a case",
    description=(
        "Adds a new testimony record with narrative text, origin platform, date, "
        "and optional media upload to an existing case. Automatically recalculates case hash."
    ),
)
async def add_case_testimony(
    case_id: UUID,
    media: Optional[UploadFile] = File(
        None,
        description="Optional testimony media file (evidence screenshot, video, audio, etc.)",
    ),
    platform: Optional[str] = Form(
        None,
        max_length=255,
        description="Platform name where event occurred (e.g. Twitter/X, WhatsApp)",
    ),
    date: Optional[datetime] = Form(
        None,
        description="Date and time of the incident or post (ISO 8601 format)",
    ),
    text: Optional[str] = Form(
        None,
        description="Detailed testimony narrative text",
    ),
    additional_context: Optional[str] = Form(
        None,
        description="Optional additional context (plain text or JSON string)",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TestimonyResponse:
    case_query = select(Case).where(Case.id == case_id, Case.user_id == current_user.id)
    case_res = await db.execute(case_query)
    case = case_res.scalar_one_or_none()

    if case is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Case with ID '{case_id}' was not found.",
        )

    if media is None and not text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You must provide at least a testimony narrative text or a media file.",
        )

    parsed_context: dict[str, Any] = {}
    if additional_context:
        try:
            parsed_json = json.loads(additional_context)
            if isinstance(parsed_json, dict):
                parsed_context = parsed_json
            else:
                parsed_context = {"raw_context": parsed_json}
        except json.JSONDecodeError, TypeError:
            parsed_context = {"text": additional_context}

    asset: Optional[Asset] = None
    if media is not None:
        file_bytes = await media.read()
        if not file_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The uploaded testimony media file is empty.",
            )

        original_filename = media.filename or "testimony_media"
        mime_type = (
            media.content_type
            or mimetypes.guess_type(original_filename)[0]
            or "application/octet-stream"
        )

        asset_id = uuid4()
        storage_key = f"cases/{case_id}/testimony/{asset_id}_{original_filename}"
        storage_service = get_storage_service()

        upload_res = await storage_service.upload(
            key=storage_key,
            data=file_bytes,
            content_type=mime_type,
            is_public=False,
            metadata={
                "original_filename": original_filename,
                "case_id": str(case_id),
                "platform": platform or "",
                "user_id": str(current_user.id),
            },
        )

        if not upload_res.success:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to store media file: {upload_res.error}",
            )

        asset = Asset(
            id=asset_id,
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

    testimony = Testimony(
        case_id=case.id,
        user_id=current_user.id,
        media_id=asset.id if asset else None,
        platform=platform,
        date=date,
        text=text,
        additional_context=parsed_context,
    )
    db.add(testimony)

    audit_logs = list(case.audit_logs)
    audit_logs.append(
        {
            "action": "testimony_added",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "actor": str(current_user.id),
            "actor_email": current_user.email,
            "details": f"Added testimony to case {case_id}",
        }
    )
    case.audit_logs = audit_logs

    await log_audit_event(
        db,
        action=AuditAction.CREATE,
        resource_type="testimony",
        resource_id=testimony.id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Added testimony to case {case_id}",
        details={"case_id": str(case_id), "platform": platform},
    )

    await db.commit()

    await update_case_hash_in_db(case_id, db)

    testimony_query = (
        select(Testimony)
        .where(Testimony.id == testimony.id)
        .options(selectinload(Testimony.media))
    )
    testimony_res = await db.execute(testimony_query)
    saved_testimony = testimony_res.scalar_one()

    return TestimonyResponse.model_validate(saved_testimony)


@router.patch(
    "/{case_id}/testimonies/{testimony_id}",
    response_model=TestimonyResponse,
    summary="Update an existing testimony",
    description=(
        "Updates testimony narrative text, platform origin, date, or additional context, and "
        "optionally replaces the media file. Automatically recalculates case hash."
    ),
)
async def update_case_testimony(
    case_id: UUID,
    testimony_id: UUID,
    media: Optional[UploadFile] = File(
        None,
        description="Optional replacement media file",
    ),
    platform: Optional[str] = Form(
        None,
        max_length=255,
        description="Updated platform name",
    ),
    date: Optional[datetime] = Form(
        None,
        description="Updated event date and time (ISO 8601 format)",
    ),
    text: Optional[str] = Form(
        None,
        description="Updated testimony narrative text",
    ),
    additional_context: Optional[str] = Form(
        None,
        description="Updated additional context (plain text or JSON string)",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TestimonyResponse:
    await require_editable_draft(db, case_id, current_user)
    query = (
        select(Testimony)
        .join(Case, Testimony.case_id == Case.id)
        .where(
            Case.id == case_id,
            Case.user_id == current_user.id,
            Testimony.id == testimony_id,
        )
        .options(selectinload(Testimony.media))
    )
    res = await db.execute(query)
    testimony = res.scalar_one_or_none()

    if testimony is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Testimony with ID '{testimony_id}' was not found for this case.",
        )

    if text is not None:
        testimony.text = text

    if platform is not None:
        testimony.platform = platform

    if date is not None:
        testimony.date = date

    if additional_context is not None:
        try:
            parsed_json = json.loads(additional_context)
            if isinstance(parsed_json, dict):
                testimony.additional_context = parsed_json
            else:
                testimony.additional_context = {"raw_context": parsed_json}
        except json.JSONDecodeError, TypeError:
            testimony.additional_context = {"text": additional_context}

    if media is not None:
        file_bytes = await media.read()
        if not file_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The replacement media file is empty.",
            )

        original_filename = media.filename or "testimony_media"
        mime_type = (
            media.content_type
            or mimetypes.guess_type(original_filename)[0]
            or "application/octet-stream"
        )

        asset_id = uuid4()
        storage_key = f"cases/{case_id}/testimony/{asset_id}_{original_filename}"
        storage_service = get_storage_service()

        upload_res = await storage_service.upload(
            key=storage_key,
            data=file_bytes,
            content_type=mime_type,
            is_public=False,
            metadata={
                "original_filename": original_filename,
                "case_id": str(case_id),
                "platform": testimony.platform or "",
                "user_id": str(current_user.id),
            },
        )

        if not upload_res.success:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to store replacement media file: {upload_res.error}",
            )

        if testimony.media:
            try:
                await storage_service.delete(
                    key=testimony.media.storage_key,
                    bucket=testimony.media.bucket,
                )
            except Exception:
                pass
            await db.delete(testimony.media)

        new_asset = Asset(
            id=asset_id,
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
        db.add(new_asset)
        await db.flush()
        testimony.media_id = new_asset.id

    case_res = await db.execute(select(Case).where(Case.id == case_id))
    case = case_res.scalar_one_or_none()
    if case:
        audit_logs = list(case.audit_logs)
        audit_logs.append(
            {
                "action": "testimony_updated",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "actor": str(current_user.id),
                "actor_email": current_user.email,
                "details": f"Updated testimony {testimony_id}",
            }
        )
        case.audit_logs = audit_logs

    await log_audit_event(
        db,
        action=AuditAction.UPDATE,
        resource_type="testimony",
        resource_id=testimony_id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Updated testimony {testimony_id} on case {case_id}",
        details={"case_id": str(case_id)},
    )

    await db.commit()

    # 5. Recalculate case SHA-256 hash
    await update_case_hash_in_db(case_id, db)

    # 6. Reload updated testimony
    updated_res = await db.execute(
        select(Testimony)
        .where(Testimony.id == testimony.id)
        .options(selectinload(Testimony.media))
    )
    saved_testimony = updated_res.scalar_one()

    return TestimonyResponse.model_validate(saved_testimony)


@router.delete(
    "/{case_id}/testimonies/{testimony_id}",
    response_model=TestimonyDeleteResponse,
    summary="Delete a testimony from a case",
    description="Deletes a testimony and cleans up its associated media asset. Automatically recalculates case hash.",
)
async def delete_case_testimony(
    case_id: UUID,
    testimony_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TestimonyDeleteResponse:
    await require_editable_draft(db, case_id, current_user)
    query = (
        select(Testimony)
        .join(Case, Testimony.case_id == Case.id)
        .where(
            Case.id == case_id,
            Case.user_id == current_user.id,
            Testimony.id == testimony_id,
        )
        .options(selectinload(Testimony.media))
    )
    res = await db.execute(query)
    testimony = res.scalar_one_or_none()

    if testimony is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Testimony with ID '{testimony_id}' was not found for this case.",
        )

    if testimony.media:
        try:
            storage_service = get_storage_service()
            await storage_service.delete(
                key=testimony.media.storage_key,
                bucket=testimony.media.bucket,
            )
        except Exception:
            pass
        await db.delete(testimony.media)

    await db.delete(testimony)

    case_res = await db.execute(select(Case).where(Case.id == case_id))
    case = case_res.scalar_one_or_none()
    if case:
        audit_logs = list(case.audit_logs)
        audit_logs.append(
            {
                "action": "testimony_deleted",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "actor": str(current_user.id),
                "actor_email": current_user.email,
                "details": f"Deleted testimony {testimony_id}",
            }
        )
        case.audit_logs = audit_logs

    await log_audit_event(
        db,
        action=AuditAction.DELETE,
        resource_type="testimony",
        resource_id=testimony_id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Deleted testimony {testimony_id} from case {case_id}",
        details={"case_id": str(case_id)},
    )

    await db.commit()

    await update_case_hash_in_db(case_id, db)

    return TestimonyDeleteResponse(
        message="Testimony successfully deleted.",
        testimony_id=testimony_id,
        case_id=case_id,
    )


@router.post(
    "/{case_id}/delete/initiate",
    response_model=CaseDeleteInitiateResponse,
    summary="Initiate case deletion (Step 1)",
    description=(
        "Initiates the dangerous case deletion process. Generates a one-time verification "
        "code (OTP), sends it to the case owner's registered email address, and logs the attempt."
    ),
)
async def initiate_case_delete(
    case_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CaseDeleteInitiateResponse:
    query = select(Case).where(Case.id == case_id, Case.user_id == current_user.id)
    res = await db.execute(query)
    case = res.scalar_one_or_none()

    if case is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Case with ID '{case_id}' was not found.",
        )

    target_key = f"case_deletion:{case_id}:{current_user.id}"
    await db.execute(
        delete(OneTimePassword).where(
            OneTimePassword.target == target_key,
            OneTimePassword.purpose == OTPPurpose.CASE_DELETION,
        )
    )

    otp_code = generate_numeric_otp(6)
    expires_in_minutes = 15
    otp_expires = datetime.now(timezone.utc) + timedelta(minutes=expires_in_minutes)

    otp_record = OneTimePassword(
        code=otp_code,
        purpose=OTPPurpose.CASE_DELETION,
        target=target_key,
        expires_at=otp_expires,
        user_id=current_user.id,
    )
    db.add(otp_record)

    email_html = render_email(
        "case_deletion.html",
        {
            "user_name": account_display_name(current_user),
            "case_no": case.case_no,
            "otp_code": otp_code,
            "expires_in_minutes": expires_in_minutes,
        },
        template_dir="cases/templates",
    )

    email_service = get_email_service()
    await email_service.send_simple(
        to=current_user.email,
        subject=f"{email_settings.brand_name} - Confirm Deletion of Case {case.case_no}",
        html=email_html,
        text=f"Your verification code to delete case {case.case_no} is: {otp_code}. It expires in {expires_in_minutes} minutes.",
    )

    audit_logs = list(case.audit_logs)
    audit_logs.append(
        {
            "action": "case_deletion_initiated",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "actor": str(current_user.id),
            "actor_email": current_user.email,
            "details": f"Case deletion OTP dispatched to {current_user.email}",
        }
    )
    case.audit_logs = audit_logs

    await log_audit_event(
        db,
        action="case.delete_initiated",
        resource_type="case",
        resource_id=case.id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Initiated deletion verification for case {case.case_no}",
        details={"case_no": case.case_no, "target_email": current_user.email},
    )

    await db.commit()

    return CaseDeleteInitiateResponse(
        message="Verification code dispatched. Please check your registered email to confirm deletion.",
        case_id=case.id,
        case_no=case.case_no,
        expires_in_minutes=expires_in_minutes,
        target_email=current_user.email,
    )


@router.post(
    "/{case_id}/delete/confirm",
    response_model=CaseDeleteConfirmResponse,
    summary="Confirm case deletion with OTP (Step 2)",
    description=(
        "Verifies the one-time password (OTP) and permanently deletes the case, "
        "including all associated testimonies, evidence files, documents, and media assets."
    ),
)
async def confirm_case_delete(
    case_id: UUID,
    payload: CaseDeleteConfirmRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CaseDeleteConfirmResponse:
    query = (
        select(Case)
        .where(Case.id == case_id, Case.user_id == current_user.id)
        .options(
            selectinload(Case.testimonies).selectinload(Testimony.media),
            selectinload(Case.evidences).selectinload(CaseEvidence.media),
            selectinload(Case.documents).selectinload(CaseDocument.media),
        )
    )
    res = await db.execute(query)
    case = res.scalar_one_or_none()

    if case is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Case with ID '{case_id}' was not found.",
        )

    target_key = f"case_deletion:{case_id}:{current_user.id}"
    otp_query = (
        select(OneTimePassword)
        .where(
            OneTimePassword.target == target_key,
            OneTimePassword.purpose == OTPPurpose.CASE_DELETION,
        )
        .order_by(OneTimePassword.date_added.desc())
    )
    otp_res = await db.execute(otp_query)
    otp_record = otp_res.scalar_one_or_none()

    if otp_record is None or not otp_record.is_valid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid, expired, or exhausted verification code. Please initiate deletion again.",
        )

    if otp_record.code != payload.otp.strip():
        otp_record.attempts += 1
        await log_audit_event(
            db,
            action="case.delete_failed",
            resource_type="case",
            resource_id=case.id,
            actor_id=current_user.id,
            actor_email=current_user.email,
            description=f"Failed OTP attempt for case {case.case_no} deletion",
            details={"case_no": case.case_no, "attempts": otp_record.attempts},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid verification code.",
        )

    storage_service = get_storage_service()
    media_assets: list[Asset] = []

    for t in case.testimonies:
        if t.media:
            media_assets.append(t.media)
    for e in case.evidences:
        if e.media:
            media_assets.append(e.media)
    for d in case.documents:
        if d.media:
            media_assets.append(d.media)

    for media_asset in media_assets:
        try:
            await storage_service.delete(
                key=media_asset.storage_key,
                bucket=media_asset.bucket,
            )
        except Exception:
            pass
        await db.delete(media_asset)

    from cases.transcription import remove_recordings
    await remove_recordings(db, case_id=case.id)
    await db.delete(otp_record)

    case_no = case.case_no
    await log_audit_event(
        db,
        action=AuditAction.DELETE,
        resource_type="case",
        resource_id=case_id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Case '{case_no}' permanently deleted after OTP verification",
        details={"case_no": case_no, "media_assets_removed": len(media_assets)},
    )

    await db.delete(case)
    await db.commit()

    return CaseDeleteConfirmResponse(
        message=f"Case '{case_no}' has been permanently deleted.",
        case_id=case_id,
        case_no=case_no,
    )
