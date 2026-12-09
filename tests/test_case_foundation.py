import copy
import unittest
from uuid import uuid4
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from includes.utils.database import Base, auto_discover_models
from users.models.users import User
from cases.assessment import AssessmentContext, AssessmentDraft
from cases.consent import LegacyConsentAcceptance as ConsentAcceptance, accept_consent, latest_consent
from cases.models.cases import Case, CaseStatus
from cases.routers.mutations import submit_case
from cases.services.assessment import store_assessment

ACCEPTANCE = dict(version="2026-11-15-v2", aiDisclosureVersion="2026-11-15", recordedTranscription=True, encryptedStorage=True,
    aiAndLawyerReview=True, editBeforeSubmission=True, legalSupportSharing=True)
CONTEXT = AssessmentContext(library_id="fictional-library", library_version="1", jurisdictions=[],
    jurisdiction_status="needs_clarification", report_language="en", output_language="en")
TEXT = "Last week he threatened to publish my photos unless I paid."
REF = dict(item_id="testimony-1", quote=TEXT)
DRAFT = dict(summary=[dict(text="The survivor reports a threat.", references=[REF])],
    timeline=[dict(text="Reported threat", references=[REF], reported_time="Last week", date_precision="approximate")],
    possible_violations=[], clarification_questions=["When did this happen?"],
    limitations=["No approved legal source was supplied."], unprocessed_evidence_ids=["photo-1"])


class ContractTests(unittest.TestCase):
    def test_rejects_incomplete_or_spoofed_consent(self):
        for changes in [{"aiAndLawyerReview": False}, {"version": "old"}, {"user_id": str(uuid4())}]:
            with self.assertRaises(ValidationError):
                ConsentAcceptance(**(ACCEPTANCE | changes))

    def test_unknown_time_and_no_matching_law_are_valid(self):
        value = copy.deepcopy(DRAFT)
        value["timeline"][0].update(reported_time=None, date_precision="unknown")
        draft = AssessmentDraft(**value)
        draft.verify_references({"testimony-1": TEXT}, {})
        self.assertEqual(draft.possible_violations, [])

    def test_invented_report_quote_rejected(self):
        draft = AssessmentDraft(**DRAFT)
        with self.assertRaises(ValueError):
            draft.verify_references({"testimony-1": "Different testimony"}, {})

    def test_legal_claim_requires_real_citation(self):
        value = copy.deepcopy(DRAFT)
        violation = dict(category="Possible coercion", reasoning="Threat reported",
            report_references=[REF], legal_references=[], uncertainties=["Unverified allegation"])
        value["possible_violations"] = [violation]
        with self.assertRaises(ValidationError):
            AssessmentDraft(**value)
        violation["legal_references"] = [dict(source_id="law-1", source_version="v1", passage="Invented provision")]
        draft = AssessmentDraft(**value)
        with self.assertRaises(ValueError):
            draft.verify_references({"testimony-1": TEXT}, {("law-1", "v1"): "Actual source text"})
        draft.verify_references({"testimony-1": TEXT}, {("law-1", "v1"): "Invented provision"})


class PersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        auto_discover_models()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.db = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.user = User(first_name="Test", last_name="Survivor", email="test@example.invalid", password_hash="unused")
        self.db.add(self.user)
        await self.db.commit()

    async def asyncTearDown(self):
        await self.db.close()
        await self.engine.dispose()

    async def test_consent_persists_actor_and_assessment_is_internal(self):
        receipt = await accept_consent(ConsentAcceptance(**ACCEPTANCE), self.db, self.user)
        self.assertEqual(receipt.user_id, self.user.id)
        self.assertIsNotNone(receipt.date_added)
        self.assertIsNone(await latest_consent(self.db, uuid4()))
        case = Case(user_id=self.user.id, case_no="TEST-1", status=CaseStatus.SUBMITTED,
            submission_consent_id=receipt.id)
        self.db.add(case)
        await self.db.flush()
        record = await store_assessment(self.db, case=case, draft=AssessmentDraft(**DRAFT), context=CONTEXT,
            report_text={"testimony-1": TEXT}, legal_passages={}, model_id="test-model", prompt_version="v1")
        await self.db.commit()
        self.assertEqual(record.result["timeline"][0]["reported_time"], "Last week")
        from cases.schemas import CaseResponse
        self.assertNotIn("assessments", CaseResponse.model_fields)
        self.assertNotIn("submission_consent_id", CaseResponse.model_fields)

    async def test_draft_without_consent_cannot_be_assessed(self):
        with self.assertRaises(ValueError):
            await store_assessment(self.db, case=Case(status=CaseStatus.DRAFT), draft=AssessmentDraft(**DRAFT), context=CONTEXT,
                report_text={"testimony-1": TEXT}, legal_passages={}, model_id="m", prompt_version="p")

    async def test_submission_requires_consent_and_preserves_later_status(self):
        case = Case(user_id=self.user.id, case_no="TEST-2", status=CaseStatus.DRAFT)
        self.db.add(case)
        await self.db.commit()
        with self.assertRaises(HTTPException) as error:
            await submit_case(case.id, self.db, self.user)
        self.assertEqual(error.exception.status_code, 409)
        receipt = await accept_consent(ConsentAcceptance(**ACCEPTANCE), self.db, self.user)
        result = await submit_case(case.id, self.db, self.user)
        self.assertEqual(result.status, CaseStatus.SUBMITTED)
        self.assertEqual(case.submission_consent_id, receipt.id)
        repeated = await submit_case(case.id, self.db, self.user)
        self.assertEqual(len(repeated.audit_logs), 1)
        case.status = CaseStatus.LAWYER_ASSIGNED
        await self.db.commit()
        with self.assertRaises(HTTPException) as error:
            await submit_case(case.id, self.db, self.user)
        self.assertEqual(error.exception.status_code, 409)
        with self.assertRaises(HTTPException) as error:
            await submit_case(case.id, self.db, SimpleNamespace(id=uuid4()))
        self.assertEqual(error.exception.status_code, 404)

    async def test_unconfirmed_jurisdiction_blocks_legal_assessment(self):
        receipt = await accept_consent(ConsentAcceptance(**ACCEPTANCE), self.db, self.user)
        case = Case(user_id=self.user.id, case_no="TEST-3", status=CaseStatus.SUBMITTED, submission_consent_id=receipt.id)
        self.db.add(case)
        await self.db.flush()
        value = copy.deepcopy(DRAFT)
        value["possible_violations"] = [dict(category="Potential issue", reasoning="Reported threat",
            report_references=[REF], legal_references=[dict(source_id="s", source_version="1", passage="Rule")], uncertainties=[])]
        with self.assertRaisesRegex(ValueError, "jurisdiction"):
            await store_assessment(self.db, case=case, draft=AssessmentDraft(**value), context=CONTEXT,
                report_text={"testimony-1": TEXT}, legal_passages={("s", "1"): "Rule"}, model_id="m", prompt_version="p")


class MigrationTests(unittest.TestCase):
    def test_upgrade_and_downgrade_preserve_existing_case(self):
        import importlib.util
        from pathlib import Path
        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        path = Path(__file__).parents[1] / "migrations/versions/a6d105consent_case_triage_foundation.py"
        spec = importlib.util.spec_from_file_location("foundation_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite:///:memory:")
        with engine.begin() as connection:
            connection.exec_driver_sql('CREATE TABLE user (id CHAR(32) PRIMARY KEY)')
            connection.exec_driver_sql('CREATE TABLE "case" (id CHAR(32) PRIMARY KEY)')
            connection.exec_driver_sql('INSERT INTO "case" VALUES (\'existing\')')
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                columns = {c["name"] for c in sa.inspect(connection).get_columns("case")}
                self.assertIn("submission_consent_id", columns)
                self.assertIn("case_assessment", sa.inspect(connection).get_table_names())
                migration.downgrade()
            self.assertEqual(connection.exec_driver_sql('SELECT id FROM "case"').scalar_one(), "existing")
            self.assertNotIn("case_consent", sa.inspect(connection).get_table_names())
        engine.dispose()

class TimelineProvenanceTests(unittest.TestCase):
    def test_invented_exact_date_is_rejected(self):
        value = copy.deepcopy(DRAFT)
        value["timeline"][0].update(reported_time="2026-10-01", date_precision="exact")
        with self.assertRaisesRegex(ValueError, "Timeline time"):
            AssessmentDraft(**value).verify_references({"testimony-1": TEXT}, {})

    def test_time_phrase_capitalization_does_not_create_a_new_date(self):
        value = copy.deepcopy(DRAFT)
        value["timeline"][0]["reported_time"] = "last week"
        AssessmentDraft(**value).verify_references({"testimony-1": TEXT}, {})
