import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from includes.utils.database import Base, auto_discover_models
from users.models.users import User
from users.models.lawyer_profile import LawyerProfile
from users.schemas import UserCreate
from cases.models.cases import Case, CaseStatus, Testimony, CaseEvidence, CaseDocument
from cases.models.triage import CaseAssessment
from cases.assessment import AssessmentDraft
from cases.consent import ConsentAcceptance, accept_consent
from cases.routers.mutations import submit_case
from cases.review import review_case, assign_lawyer, Assignment, get_assessment, get_preparation, request_triage
from configs.triage import TriageSettings
from triage.models import TriageJob
from triage.queue import enqueue_submission, claim_job, utcnow
from triage.worker import drain, run_once
from triage.engine import ModelUnavailable
from messaging.models.conversation import Conversation, ConversationParticipant
from messaging.access import require_conversation_access

TEXT = "Last week a man threatened to publish my photos unless I paid him."


class FictionalEngine:
    model_id = "fake-model"
    prompt_version = "test-v1"
    def assess(self, snapshot):
        item, text = next(iter(snapshot["report_text"].items()))
        ref = {"item_id": item, "quote": text}
        return AssessmentDraft(summary=[{"text": "The survivor reports a threat.", "references": [ref]}],
            affidavit_statements=[{"text": "A man threatened to publish my photos unless I paid him.", "references": [ref]}],
            timeline=[{"text": "Reported threat", "references": [ref], "reported_time": "Last week", "date_precision": "approximate"}],
            possible_violations=[], clarification_questions=["Where did the incident happen?"],
            limitations=["Fictional test; no applicable legal source supplied."],
            unprocessed_evidence_ids=snapshot["unprocessed_evidence_ids"]), {}


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        auto_discover_models()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.db = self.sessions()
        self.owner = User(email="owner@example.invalid")
        self.organizer = User(email="organizer@example.invalid", role="organisation")
        self.lawyer = User(email="lawyer@example.invalid", role="lawyer")
        self.other = User(email="other@example.invalid", role="organisation", organization_key="other")
        self.db.add_all([self.owner, self.organizer, self.lawyer, self.other])
        await self.db.commit()
        self.db.add(LawyerProfile(user_id=self.lawyer.id, country='Test Country', city='Test City', professional_title='Lawyer', practising_jurisdiction='TEST', registration_body='Fictional Registry', registration_number='TEST-001', verified_at=utcnow()))
        await self.db.commit()
        self.case = Case(case_no="FICTIONAL-1", lawyer_sharing_allowed=True, user_id=self.owner.id,
            testimonies=[Testimony(text=TEXT, user_id=self.owner.id)], evidences=[], documents=[])
        self.db.add(self.case)
        await self.db.commit()
        self.receipt = await accept_consent(ConsentAcceptance(version="2026-11-27-v3", caseId=self.case.id,
            encryptedStorage=True, editBeforeSubmission=True, legalSupportSharing=True,
            aiCaseAssessment=True), self.db, self.owner)
        self.settings = TriageSettings(_env_file=None, provider="bedrock", enabled=True, allowed_user_ids={self.owner.id},
            knowledge_base_id="TESTSTORE0", source_s3_prefix="s3://fictional-reference/", library_id="fictional", library_version="1")

    async def asyncTearDown(self):
        await self.db.close()
        await self.engine.dispose()

    async def submit(self):
        with patch("cases.routers.mutations.get_triage_settings", return_value=self.settings):
            await submit_case(self.case.id, self.db, self.owner)

    async def test_submission_to_persisted_assessment_and_retry_is_idempotent(self):
        await self.submit()
        await self.submit()
        jobs = (await self.db.scalars(select(TriageJob))).all()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].snapshot["report_text"], {f"testimony:{self.case.testimonies[0].id}": TEXT})
        # Editing the live narrative does not change the submitted snapshot.
        self.case.testimonies[0].text = "Edited later"
        await self.db.commit()
        self.assertTrue(await run_once(self.sessions, self.settings, FictionalEngine()))
        self.assertFalse(await run_once(self.sessions, self.settings, FictionalEngine()))
        await self.db.refresh(self.case)
        await self.db.refresh(self.organizer)
        result = await get_assessment(self.case.id, self.db, self.organizer)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["assessment"]["result"]["summary"][0]["references"][0]["quote"], TEXT)
        with self.assertRaises(HTTPException):
            await get_assessment(self.case.id, self.db, self.owner)

    async def test_assignment_and_organization_scope(self):
        await self.submit()
        for user in [self.owner, self.lawyer, self.other]:
            with self.assertRaises(HTTPException):
                await review_case(self.db, user, self.case.id)
        await assign_lawyer(self.case.id, Assignment(lawyer_id=self.lawyer.id), self.db, self.organizer)
        self.assertEqual((await review_case(self.db, self.lawyer, self.case.id)).id, self.case.id)
        with self.assertRaises(HTTPException):
            await assign_lawyer(self.case.id, Assignment(lawyer_id=self.other.id), self.db, self.organizer)
        with self.assertRaises(HTTPException):
            await assign_lawyer(self.case.id, Assignment(lawyer_id=self.lawyer.id), self.db, self.owner)

    async def test_case_messaging_revokes_reassigned_lawyer(self):
        await self.submit()
        await assign_lawyer(self.case.id, Assignment(lawyer_id=self.lawyer.id), self.db, self.organizer)
        conv = Conversation(case_id=self.case.id, created_by_id=self.owner.id)
        self.db.add(conv)
        await self.db.flush()
        self.db.add(ConversationParticipant(conversation_id=conv.id, user_id=self.lawyer.id))
        await self.db.commit()
        self.assertEqual((await require_conversation_access(self.db, self.lawyer, conv.id)).id, conv.id)
        self.case.assigned_lawyer_id = None
        await self.db.commit()
        with self.assertRaises(HTTPException):
            await require_conversation_access(self.db, self.lawyer, conv.id)

    async def test_transient_failure_retries_and_final_expired_lease_fails(self):
        await self.submit()
        class Unavailable(FictionalEngine):
            def assess(self, snapshot):
                raise ModelUnavailable
        await run_once(self.sessions, self.settings, Unavailable())
        self.db.expire_all()
        job = await self.db.scalar(select(TriageJob))
        self.assertEqual(job.status, "queued")
        self.assertEqual(job.error_code, "model_unavailable")
        job.status, job.attempts, job.lease_until = "processing", self.settings.max_attempts, utcnow() - timedelta(seconds=1)
        await self.db.commit()
        self.assertIsNone(await claim_job(self.db, self.settings))
        await self.db.refresh(job)
        self.assertEqual(job.status, "failed")

    async def test_submission_wakes_worker_after_the_job_commits(self):
        in_transaction = []
        with patch("cases.routers.mutations.wake_worker",
                side_effect=lambda settings: in_transaction.append(self.db.in_transaction())) as wake:
            await self.submit()
        wake.assert_called_once_with(self.settings)
        self.assertEqual(in_transaction, [False])

    async def test_submission_outside_the_organization_does_not_wake_worker(self):
        self.settings.organization_key = "other"
        with patch("cases.routers.mutations.wake_worker") as wake:
            await self.submit()
        wake.assert_not_called()

    async def test_staff_retry_of_a_failed_job_wakes_worker(self):
        await self.submit()
        job = await self.db.scalar(select(TriageJob))
        job.status = "failed"
        await self.db.commit()
        with patch("cases.review.get_triage_settings", return_value=self.settings), \
                patch("cases.review.wake_worker") as wake:
            result = await request_triage(self.case.id, self.db, self.organizer)
        self.assertEqual(result["status"], "queued")
        wake.assert_called_once_with(self.settings)

    async def test_drain_processes_every_queued_job_then_stops(self):
        await self.submit()
        first = await self.db.scalar(select(TriageJob))
        self.db.add(TriageJob(case_id=self.case.id, snapshot=first.snapshot, snapshot_digest="second-version",
            available_after=utcnow()))
        await self.db.commit()
        self.assertFalse(await drain(self.sessions, self.settings, FictionalEngine()))
        self.db.expire_all()
        self.assertEqual([job.status for job in (await self.db.scalars(select(TriageJob))).all()], ["complete", "complete"])

    async def test_drain_waits_for_a_transient_retry_within_the_run(self):
        await self.submit()
        class FlakyEngine(FictionalEngine):
            calls = 0
            def assess(self, snapshot):
                FlakyEngine.calls += 1
                if FlakyEngine.calls == 1:
                    raise ModelUnavailable
                return super().assess(snapshot)
        waits = []
        async def fast_forward(seconds):
            waits.append(seconds)
            async with self.sessions() as db:
                await db.execute(update(TriageJob).values(available_after=utcnow()))
                await db.commit()
        with patch("triage.worker.asyncio.sleep", fast_forward):
            self.assertFalse(await drain(self.sessions, self.settings, FlakyEngine()))
        self.assertEqual(len(waits), 1)
        self.assertTrue(0 < waits[0] <= 30)
        self.db.expire_all()
        job = await self.db.scalar(select(TriageJob))
        self.assertEqual((job.status, job.attempts), ("complete", 2))

    async def test_drain_leaves_queued_work_for_the_next_run_near_its_deadline(self):
        await self.submit()
        engine = Mock()
        self.assertTrue(await drain(self.sessions, self.settings, engine, remaining=lambda: 60))
        engine.assess.assert_not_called()
        self.assertEqual((await self.db.scalar(select(TriageJob))).status, "queued")

    async def test_disabled_does_not_enqueue_and_account_allowlist_is_not_required(self):
        self.case.status = CaseStatus.SUBMITTED
        self.case.submission_consent_id = self.receipt.id
        disabled = TriageSettings(_env_file=None)
        self.assertIsNone(await enqueue_submission(self.db, self.case, disabled))
        self.settings.allowed_user_ids = {uuid4()}
        self.assertIsNotNone(await enqueue_submission(self.db, self.case, self.settings))

    async def test_ordinary_survivor_processes_without_an_account_allowlist(self):
        self.settings.allowed_user_ids = set()
        await self.submit()
        self.assertTrue(await run_once(self.sessions, self.settings, FictionalEngine()))
        self.db.expire_all()
        job = await self.db.scalar(select(TriageJob))
        self.assertEqual(job.status, "complete")
        self.assertIsNotNone(job.assessment_id)

    async def test_cfa_pilot_requires_fictional_marker_and_matching_organization(self):
        self.case.status = CaseStatus.SUBMITTED
        self.case.submission_consent_id = self.receipt.id
        self.settings.provider = "cfa"
        self.assertIsNone(await enqueue_submission(self.db, self.case, self.settings))
        self.case.testimonies[0].text = "[FICTIONAL TEST] " + TEXT
        self.case.organization_key = "other"
        self.assertIsNone(await enqueue_submission(self.db, self.case, self.settings))
        self.case.organization_key = "default"
        self.assertIsNotNone(await enqueue_submission(self.db, self.case, self.settings))

    async def test_changed_processor_cannot_send_old_queued_report(self):
        await self.submit()
        self.settings.model_id = "replacement-model"
        from unittest.mock import Mock
        engine = Mock()
        self.assertTrue(await run_once(self.sessions, self.settings, engine))
        engine.assess.assert_not_called()
        job = await self.db.scalar(select(TriageJob))
        self.assertEqual(job.status, "failed")
        # Explicitly enqueueing the same report under the new policy creates a new version.
        replacement = await enqueue_submission(self.db, self.case, self.settings)
        self.assertNotEqual(job.id, replacement.id)

    async def test_staff_and_assigned_lawyer_receive_exact_retrieved_sources(self):
        await self.submit()
        class SourcedEngine(FictionalEngine):
            def assess(self, snapshot):
                draft, _ = super().assess(snapshot)
                return draft, {("cfa://private/fictional", "test-v1:hash"): "Invented test source, not law."}
        await run_once(self.sessions, self.settings, SourcedEngine())
        await assign_lawyer(self.case.id, Assignment(lawyer_id=self.lawyer.id), self.db, self.organizer)
        for user in [self.organizer, self.lawyer]:
            result = await get_assessment(self.case.id, self.db, user)
            source = result["assessment"]["result"]["retrieved_sources"][0]
            self.assertEqual(source["text"], "Invented test source, not law.")
            self.assertEqual(source["source_version"], "test-v1:hash")
        for user in [self.owner, self.other]:
            with self.assertRaises(HTTPException):
                await get_assessment(self.case.id, self.db, user)

    async def test_preparation_preserves_inventory_snapshot_and_does_not_create_filed_documents(self):
        evidence = CaseEvidence(context="A fictional screenshot description", variant="link", link="https://example.invalid/test")
        self.case.evidences.append(evidence)
        await self.db.commit()
        await self.submit()
        evidence.context = "Edited after submission"
        await self.db.commit()
        await run_once(self.sessions, self.settings, FictionalEngine())
        await assign_lawyer(self.case.id, Assignment(lawyer_id=self.lawyer.id), self.db, self.organizer)
        for user in [self.organizer, self.lawyer]:
            pack = (await get_preparation(self.case.id, self.db, user))["preparation"]
            self.assertEqual(pack["affidavit"]["paragraphs"][0]["references"][0]["quote"], TEXT)
            self.assertEqual(pack["affidavit"]["execution_status"], "not_sworn_or_signed")
            self.assertEqual(pack["evidence_inventory"]["items"][0]["description"], "A fictional screenshot description")
            self.assertEqual(pack["evidence_inventory"]["items"][0]["processing_status"], "not_analyzed")
        self.assertEqual((await self.db.scalars(select(CaseDocument))).all(), [])
        self.assertEqual(self.case.status, CaseStatus.LAWYER_ASSIGNED)
        for user in [self.owner, self.other]:
            with self.assertRaises(HTTPException):
                await get_preparation(self.case.id, self.db, user)

    def test_public_signup_cannot_choose_staff_privileges(self):
        with self.assertRaises(ValidationError):
            UserCreate(email="test@example.com", password="example123", role="organisation")
