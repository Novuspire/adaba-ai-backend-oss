import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from cases.assessment import AssessmentContext
from cases.consent import assessment_allowed
from cases.models.cases import Case
from configs.triage import TriageSettings
from triage.models import TriageJob
from triage.engine import PROMPT_VERSION
from triage.cfa_engine import CFA_PROMPT_VERSION
from cases.preparation import DRAFTING_POLICY_VERSION


def utcnow():
    return datetime.now(timezone.utc)


def processor_spec(settings):
    spec = {"provider": settings.provider, "organization": settings.organization_key,
        "model": settings.cfa_model_id if settings.provider == "cfa" else settings.model_id,
        "prompt": CFA_PROMPT_VERSION if settings.provider == "cfa" else PROMPT_VERSION,
        "drafting_policy": hashlib.sha256(json.dumps({"version": DRAFTING_POLICY_VERSION,
            "templates": [item.model_dump() for item in settings.approved_affidavit_templates],
            "fallback_enabled": settings.affidavit_fallback_enabled}, sort_keys=True).encode()).hexdigest()}
    if settings.provider == "cfa":
        spec.update({"store": settings.cfa_private_knowledge_base_id,
            "gateway": settings.cfa_base_url.rstrip("/"),
            "approval_digest": hashlib.sha256(json.dumps([item.model_dump() for item in settings.approved_cfa_passages], sort_keys=True).encode()).hexdigest(),
            "fictional": settings.allow_fictional_sources})
        spec["fictional_reports_only"] = settings.fictional_reports_only
        if settings.cfa_shared_knowledge_base_id:
            spec["shared_store"] = settings.cfa_shared_knowledge_base_id
    return spec


async def enqueue_submission(db: AsyncSession, case: Case, settings: TriageSettings):
    if not settings.enabled or case.user_id is None or case.organization_key != settings.organization_key:
        return None
    if not await assessment_allowed(db, case):
        return None
    # No automatic claim of applicable jurisdiction. An authorized reviewer can
    # configure the case context before processing/reprocessing.
    supplied = case.assessment_context or {}
    context = AssessmentContext(
        library_id=settings.library_id, library_version=settings.library_version,
        jurisdictions=supplied.get("jurisdictions", []),
        jurisdiction_status=supplied.get("jurisdiction_status", "needs_clarification"),
        report_language=supplied.get("report_language", "und"),
        output_language=supplied.get("output_language", "en"),
    )
    text = {}
    unprocessed = []
    inventory = []
    for testimony in case.testimonies:
        if testimony.text and testimony.text.strip():
            text[f"testimony:{testimony.id}"] = testimony.text
        details = testimony.additional_context or {}
        for field in ["reported_date", "involved_people", "is_recurring", "platforms"]:
            value = details.get(field)
            if value:
                text[f"testimony:{testimony.id}:{field}"] = json.dumps(value, ensure_ascii=False) if isinstance(value, list) else str(value)
        if testimony.media_id:
            unprocessed.append(str(testimony.media_id))
            inventory.append({"id": str(testimony.media_id), "kind": "testimony_attachment", "description": None,
                "processing_status": "not_analyzed"})
    for evidence in case.evidences:
        if evidence.context and evidence.context.strip():
            text[f"evidence-context:{evidence.id}"] = evidence.context
        unprocessed.append(str(evidence.id))
        inventory.append({"id": str(evidence.id), "kind": str(evidence.variant), "description": evidence.context,
            "processing_status": "not_analyzed"})
    if settings.provider == "cfa" and settings.fictional_reports_only and not any("[FICTIONAL TEST]" in value for value in text.values()):
        return None
    from cases.models.story import StoryRevision
    story_version = await db.scalar(select(StoryRevision.version).where(StoryRevision.case_id == case.id,
        StoryRevision.confirmed.is_(True), StoryRevision.kind != 'legacy_original').order_by(StoryRevision.version.desc()).limit(1)) or 0
    from cases.models.timeline import TimelineRevision
    timeline = await db.scalar(select(TimelineRevision).where(TimelineRevision.case_id == case.id,
        TimelineRevision.status != 'private_draft').order_by(TimelineRevision.version.desc()).limit(1))
    if timeline:
        text['survivor_timeline'] = json.dumps({'status': timeline.status, 'events': [
            {key: event.get(key) for key in ('id', 'text', 'reported_time', 'order_uncertain')}
            for event in timeline.events]}, ensure_ascii=False)
    snapshot = {"timeline_version": timeline.version if timeline else 0, "story_version": story_version, "report_text": text, "unprocessed_evidence_ids": sorted(set(unprocessed)), "evidence_inventory": inventory,
        "processor": processor_spec(settings),
        "context": context.model_dump(mode="json"), "consent_id": str(case.submission_consent_id)}
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    existing = await db.scalar(select(TriageJob).where(TriageJob.case_id == case.id, TriageJob.snapshot_digest == digest))
    if existing:
        return existing
    job = TriageJob(case_id=case.id, snapshot=snapshot, snapshot_digest=digest, available_after=utcnow())
    db.add(job)
    await db.flush()
    return job


async def claim_job(db: AsyncSession, settings: TriageSettings):
    now = utcnow()
    eligible = or_(and_(TriageJob.status == "queued", TriageJob.available_after <= now),
        and_(TriageJob.status == "processing", TriageJob.lease_until <= now))
    # Jobs whose final attempt died must become visibly failed, not stay running.
    await db.execute(update(TriageJob).where(eligible, TriageJob.attempts >= settings.max_attempts).values(
        status="failed", error_code="attempts_exhausted", lease_token=None, lease_until=None))
    candidate = await db.scalar(select(TriageJob.id).where(eligible, TriageJob.attempts < settings.max_attempts)
        .order_by(TriageJob.available_after, TriageJob.id).limit(1))
    if candidate is None:
        await db.commit()
        return None
    token = str(uuid4())
    claimed = await db.scalar(update(TriageJob).where(TriageJob.id == candidate, eligible,
        TriageJob.attempts < settings.max_attempts).values(status="processing", attempts=TriageJob.attempts + 1,
        lease_token=token, lease_until=now + timedelta(seconds=settings.lease_seconds), error_code=None)
        .returning(TriageJob.id))
    await db.commit()
    if claimed is None:
        return None
    return claimed, token
