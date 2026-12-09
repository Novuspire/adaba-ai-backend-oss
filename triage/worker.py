"""Run with python -m triage.worker --once, --drain, as a supervised worker process or as a Lambda handler."""
import argparse
import asyncio
import math
from datetime import timedelta, timezone
from sqlalchemy import func, select, update
from sqlalchemy.orm import configure_mappers
from cases.assessment import AssessmentContext
from cases.consent import assessment_allowed
from cases.models.cases import Case, CaseStatus
from cases.services.assessment import store_assessment
from configs.triage import get_triage_settings
from includes.utils.database import db_adapter, auto_discover_models
from library.triage_sources import active_sources
from triage.engine import ModelUnavailable, ProviderConfigurationError, PREVIOUS_PROMPT_VERSION
from triage.cfa_engine import create_assessment_engine, CfaAssessmentEngine, PREVIOUS_CFA_PROMPT_VERSIONS
from triage.models import TriageJob
from triage.queue import claim_job, utcnow, processor_spec
from triage.wake import wake_worker

# Transient failures requeue 30-60 seconds later; a draining run waits for them.
RETRY_WAIT_SECONDS = 120
# Stop claiming when less than one slow assessment's time remains.
DEADLINE_MARGIN_SECONDS = 300


class LegalSourcesChanged(RuntimeError):
    pass


async def run_once(session_factory, settings, engine):
    if not settings.enabled:
        return False
    async with session_factory() as db:
        claim = await claim_job(db, settings)
        if claim is None:
            return False
        job_id, token = claim
        job = await db.get(TriageJob, job_id)
        snapshot = job.snapshot
        case = await db.get(Case, job.case_id)
        eligible = case and case.organization_key == settings.organization_key and case.status != CaseStatus.CLOSED and case.user_id is not None and str(case.submission_consent_id) == snapshot["consent_id"]
        eligible = eligible and await assessment_allowed(db, case)
    try:
        if not eligible:
            raise ValueError("case_not_eligible")
        processor = processor_spec(settings)
        queued_processor = snapshot.get("processor")
        previous_processors = [{**processor, "prompt": PREVIOUS_PROMPT_VERSION}]
        if settings.provider == "cfa":
            private_processor = {key: value for key, value in processor.items() if key != "shared_store"}
            previous_processors = [{**private_processor, "prompt": version} for version in PREVIOUS_CFA_PROMPT_VERSIONS]
        if queued_processor not in (processor, *previous_processors):
            raise ValueError("processor_configuration_changed")
        if settings.provider == "cfa" and settings.fictional_reports_only and not any(
            "[FICTIONAL TEST]" in value for value in snapshot["report_text"].values()):
            raise ValueError("fictional_pilot_only")
        catalog = None
        if isinstance(engine, CfaAssessmentEngine):
            async with session_factory() as db:
                catalog = await active_sources(db, settings)
            engine_settings = settings if queued_processor == processor else settings.model_copy(
                update={"cfa_shared_knowledge_base_id": ""})
            engine = CfaAssessmentEngine(engine_settings, catalog_sources=catalog)
        draft, legal = await asyncio.to_thread(engine.assess, snapshot)
        async with session_factory() as db:
            if catalog is not None:
                current = await active_sources(db, settings, lock=True)
                if current != catalog:
                    raise LegalSourcesChanged
            job = await db.scalar(select(TriageJob).where(TriageJob.id == job_id,
                TriageJob.status == "processing", TriageJob.lease_token == token,
                TriageJob.lease_until > utcnow()).with_for_update())
            if job is None:
                return True  # An expired worker cannot publish a result.
            case = await db.scalar(select(Case).where(Case.id == job.case_id).with_for_update())
            if case is None or case.organization_key != settings.organization_key or case.status == CaseStatus.CLOSED or case.user_id is None or str(case.submission_consent_id) != snapshot["consent_id"]:
                raise ValueError("case_not_eligible")
            # This is a versioned snapshot, not a re-read of edited testimony.
            record = await store_assessment(db, case=case, draft=draft,
                context=AssessmentContext(**snapshot["context"]), report_text=snapshot["report_text"],
                legal_passages=legal, model_id=engine.model_id, prompt_version=engine.prompt_version,
                evidence_inventory=snapshot.get("evidence_inventory"),
                document_templates=settings.approved_affidavit_templates,
                allow_fictional_templates=settings.allow_fictional_sources,
                affidavit_fallback_enabled=settings.affidavit_fallback_enabled,
                retrieval_coverage=engine.retrieval_coverage if isinstance(engine, CfaAssessmentEngine) else None)
            from mailer.service import enqueue
            await enqueue(db, case, case.user_id, 'documents', f'documents:{record.id}:survivor')
            if case.lawyer_sharing_allowed:
                await enqueue(db, case, case.assigned_lawyer_id, 'documents', f'documents:{record.id}:lawyer')
            job.status, job.assessment_id, job.lease_token, job.lease_until = "complete", record.id, None, None
            await db.commit()
    except Exception as error:
        transient = isinstance(error, (ModelUnavailable, LegalSourcesChanged))
        async with session_factory() as db:
            job = await db.get(TriageJob, job_id)
            retry = transient and job is not None and job.attempts < settings.max_attempts
            await db.execute(update(TriageJob).where(TriageJob.id == job_id, TriageJob.status == "processing",
                TriageJob.lease_token == token).values(status="queued" if retry else "failed",
                available_after=utcnow() + timedelta(seconds=30 * (job.attempts if job else 1)),
                lease_token=None, lease_until=None,
                error_code="legal_sources_changed" if isinstance(error, LegalSourcesChanged) else
                "model_unavailable" if transient else "provider_configuration" if isinstance(error, ProviderConfigurationError) else "assessment_validation_failed"))
            await db.commit()
        # Never log exceptions containing survivor text, source text or AWS payloads.
    return True


async def next_retry_delay(session_factory, settings):
    """Seconds until the earliest queued job is claimable, or None when none is queued."""
    async with session_factory() as db:
        due = await db.scalar(select(func.min(TriageJob.available_after)).where(
            TriageJob.status == "queued", TriageJob.attempts < settings.max_attempts))
    if due is None:
        return None
    if due.tzinfo is None:  # SQLite returns naive UTC values.
        due = due.replace(tzinfo=timezone.utc)
    return max(0.0, (due - utcnow()).total_seconds())


async def drain(session_factory, settings, engine, remaining=lambda: math.inf):
    """Process until the queue is empty, waiting briefly for scheduled retries.

    Returns True when queued work is left for another run because time ran out.
    """
    if not settings.enabled:
        return False
    while True:
        if remaining() < DEADLINE_MARGIN_SECONDS:
            return await next_retry_delay(session_factory, settings) is not None
        if await run_once(session_factory, settings, engine):
            continue
        delay = await next_retry_delay(session_factory, settings)
        if delay is None or delay > RETRY_WAIT_SECONDS:
            return False  # Later retries and expired leases fall to the scheduled safety run.
        if remaining() - delay < DEADLINE_MARGIN_SECONDS:
            return True
        await asyncio.sleep(delay)


async def main(once=False, check=False, drain_queue=False, remaining=lambda: math.inf):
    settings = get_triage_settings()
    if not settings.enabled:
        raise SystemExit("Triage is disabled; configure an explicit pilot before starting the worker.")
    # Initial adapter imports can encounter circular dependencies. Discover again
    # after this entry point's imports are complete, before any ORM operation.
    auto_discover_models()
    configure_mappers()
    engine = create_assessment_engine(settings)
    try:
        if check:
            async with db_adapter.session_factory() as db:
                await db.execute(select(TriageJob.id).limit(1))
            return
        if drain_queue:
            return await drain(db_adapter.session_factory, settings, engine, remaining)
        while True:
            processed = await run_once(db_adapter.session_factory, settings, engine)
            if once:
                return
            if not processed:
                await asyncio.sleep(2)
    finally:
        await db_adapter.close()


async def drain_email_jobs(remaining):
    # The email-only entry point must initialize models independently of FastAPI
    # and release pooled connections before asyncio.run closes its event loop.
    from mailer.service import drain
    auto_discover_models()
    configure_mappers()
    try:
        from mailer.checkins import schedule_checkins
        await schedule_checkins(db_adapter.session_factory)
        await drain(db_adapter.session_factory, remaining=remaining)
    finally:
        await db_adapter.close()


def handler(event, context):
    """AWS Lambda entry point for submission wakes and the scheduled safety run.

    Drains the queue, then hands any remainder to a fresh invocation.
    """
    from library.worker import drain as drain_library
    from cases.transcription_worker import run as run_transcription
    if event.get('transcription_only'):
        asyncio.run(run_transcription(remaining=lambda: context.get_remaining_time_in_millis() / 1000))
        return
    if event.get('email_only'):
        asyncio.run(run_transcription(remaining=lambda: context.get_remaining_time_in_millis() / 1000))
        asyncio.run(drain_email_jobs(remaining=lambda: context.get_remaining_time_in_millis() / 1000))
        return
    asyncio.run(drain_email_jobs(remaining=lambda: context.get_remaining_time_in_millis() / 1000))
    if event.get('library_only'):
        asyncio.run(drain_library(remaining=lambda: context.get_remaining_time_in_millis() / 1000))
        return
    if asyncio.run(main(drain_queue=True, remaining=lambda: context.get_remaining_time_in_millis() / 1000)):
        wake_worker(get_triage_settings())
    asyncio.run(drain_email_jobs(remaining=lambda: context.get_remaining_time_in_millis() / 1000))
    asyncio.run(run_transcription(remaining=lambda: context.get_remaining_time_in_millis() / 1000))
    # Existing daily safety invocation also recovers a failed upload wake.
    asyncio.run(drain_library(remaining=lambda: context.get_remaining_time_in_millis() / 1000))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--drain", action="store_true", help="Process until the queue is empty, then exit")
    parser.add_argument("--check", action="store_true", help="Read-only configuration, ORM and database startup check")
    args = parser.parse_args()
    asyncio.run(main(args.once, args.check, args.drain))
