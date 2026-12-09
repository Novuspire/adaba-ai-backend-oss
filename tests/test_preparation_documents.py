import json
from io import BytesIO
from pathlib import Path
import unittest
from uuid import uuid4
import httpx
from docx import Document
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from cases.consent import accept_consent, LegacyConsentAcceptance as ConsentAcceptance
from cases.models.cases import Case, CaseStatus
from cases.models.triage import CaseAssessment, PreparationReview
from cases.document_exports import NOTICE, render_document
from includes.utils.database import Base, auto_discover_models, get_db
from includes.utils.security import create_access_token
from main import app
from triage.models import TriageJob
from triage.queue import utcnow
from users.models.users import User
from users.models.lawyer_profile import LawyerProfile


class PreparationDocumentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        auto_discover_models()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection: await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db:
            owner = User(email="survivor@example.com")
            self.staff = User(email="staff@example.com", role="organisation")
            self.lawyer = User(email="lawyer@example.com", role="lawyer")
            self.other = User(email="other@example.com", role="organisation", organization_key="other")
            db.add_all([owner, self.staff, self.lawyer, self.other]); await db.commit()
            db.add(LawyerProfile(user_id=self.lawyer.id, country='Test Country', city='Test City', professional_title='Lawyer', practising_jurisdiction='TEST', registration_body='Fictional Test Registry', registration_number='TEST-001', verified_at=utcnow()))
            await db.commit()
            receipt = await accept_consent(ConsentAcceptance(version="2026-11-15-v2", aiDisclosureVersion="2026-11-15", recordedTranscription=True, encryptedStorage=True,
                aiAndLawyerReview=True, editBeforeSubmission=True, legalSupportSharing=True), db, owner)
            self.owner = owner
            case = Case(case_no="FICTIONAL-DOCS", user_id=owner.id, status=CaseStatus.LAWYER_ASSIGNED,
                submission_consent_id=receipt.id, assigned_lawyer_id=self.lawyer.id, lawyer_sharing_allowed=True)
            db.add(case); await db.flush(); self.case_id = case.id
            fixture = json.loads((Path(__file__).resolve().parents[1] / "tests/fixtures/triage/cfa-fictional-assessment-output.json").read_text())["confirmed_jurisdiction"]["assessment"]
            self.record = CaseAssessment(case_id=case.id, consent_id=receipt.id, input_digest="test-digest",
                model_id=fixture["model_id"], prompt_version=fixture["prompt_version"], context=fixture["context"], result=fixture["result"])
            db.add(self.record); await db.flush()
            db.add(TriageJob(case_id=case.id, snapshot_digest="fictional", snapshot={}, status="complete",
                assessment_id=self.record.id, available_after=utcnow()))
            await db.commit()
        async def isolated_db():
            async with self.sessions() as db: yield db
        app.dependency_overrides[get_db] = isolated_db
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated")
        self.base = f"/review/cases/{self.case_id}"

    async def asyncTearDown(self):
        await self.client.aclose(); app.dependency_overrides.clear(); await self.engine.dispose()

    def auth(self, user): return {"Authorization": "Bearer " + create_access_token(subject=str(user.id))}
    def payload(self, **kwargs):
        return {"assessment_id": str(self.record.id), "document_type": "affidavit", "decision": "reviewed", "expected_review_id": None, **kwargs}
    def download_path(self, kind="affidavit", format="docx", review_id=None):
        return f"{self.base}/documents/{kind}/download?format={format}&assessment_id={self.record.id}" + (f"&review_id={review_id}" if review_id else "")

    async def test_workspace_and_download_enforce_assignment_organization_and_survivor_boundaries(self):
        for user in [self.staff, self.lawyer]:
            response = await self.client.get(self.base + "/documents", headers=self.auth(user))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(response.json()["documents"]), 4)
        for user in [self.owner, self.other]:
            for path in [self.base + "/documents", self.download_path()]:
                self.assertEqual((await self.client.get(path, headers=self.auth(user))).status_code, 404)
            self.assertEqual((await self.client.post(self.base + "/document-reviews", headers=self.auth(user), json=self.payload())).status_code, 404)
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id); case.assigned_lawyer_id = None; await db.commit()
        self.assertEqual((await self.client.get(self.download_path(), headers=self.auth(self.lawyer))).status_code, 404)

    async def test_edits_and_reviews_are_immutable_and_stale_reviews_conflict(self):
        text = "I report fictional unwanted contact. <img src='https://example.invalid/image'>"
        first = await self.client.post(self.base + "/document-reviews", headers=self.auth(self.staff), json=self.payload(edited_text=text, notes="Checked the fictional draft."))
        self.assertEqual(first.status_code, 200, first.text)
        review = first.json()
        second = await self.client.post(self.base + "/document-reviews", headers=self.auth(self.lawyer),
            json=self.payload(expected_review_id=review["id"], decision="changes_requested", notes="Confirm the reported dates."))
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["document_text"], text)
        stale = await self.client.post(self.base + "/document-reviews", headers=self.auth(self.staff), json=self.payload(expected_review_id=review["id"]))
        self.assertEqual(stale.status_code, 409)
        self.assertEqual((await self.client.get(self.download_path(review_id=review["id"]), headers=self.auth(self.staff))).status_code, 409)
        async with self.sessions() as db:
            self.assertEqual(len((await db.scalars(select(PreparationReview))).all()), 2)
            record = await db.get(CaseAssessment, self.record.id)
            self.assertNotEqual(record.result["case_preparation"]["affidavit"]["rendered_text"], text)
        download = await self.client.get(self.download_path(format="pdf", review_id=second.json()["id"]), headers=self.auth(self.lawyer))
        self.assertEqual(download.status_code, 200)
        self.assertIn("example.invalid/image", "".join(page.extract_text() for page in PdfReader(BytesIO(download.content)).pages))

    async def test_all_four_documents_download_as_real_word_and_pdf_with_draft_notice(self):
        for kind in ["affidavit", "evidence_inventory", "clarifications", "case_summary"]:
            for format in ["docx", "pdf"]:
                response = await self.client.get(self.download_path(kind, format), headers=self.auth(self.staff))
                self.assertEqual(response.status_code, 200, response.text[:100] if response.status_code != 200 else "")
                self.assertEqual(response.headers["cache-control"], "private, no-store")
                self.assertIn("attachment", response.headers["content-disposition"])
                if format == "docx":
                    self.assertTrue(response.content.startswith(b"PK"))
                    text = "\n".join(paragraph.text for paragraph in Document(BytesIO(response.content)).paragraphs)
                else:
                    self.assertTrue(response.content.startswith(b"%PDF"))
                    text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)
                self.assertIn("FICTIONAL-DOCS", text)
                self.assertIn(NOTICE, text)

    async def test_new_assessment_invalidates_review_and_download_without_transferring_decision(self):
        async with self.sessions() as db:
            db.add(TriageJob(case_id=self.case_id, snapshot_digest="new-version", snapshot={}, status="queued", available_after=utcnow()))
            await db.commit()
        response = await self.client.post(self.base + "/document-reviews", headers=self.auth(self.staff), json=self.payload())
        self.assertEqual(response.status_code, 409)
        self.assertEqual((await self.client.get(self.download_path(), headers=self.auth(self.staff))).status_code, 409)
        workspace = (await self.client.get(self.base + "/documents", headers=self.auth(self.staff))).json()
        self.assertEqual(workspace["status"], "queued"); self.assertEqual(workspace["documents"], [])

    async def test_review_validation_and_closed_case_read_only(self):
        for payload in [self.payload(decision="changes_requested", notes=""), self.payload(document_type="evidence_inventory", edited_text="fake"), self.payload(reviewer_id=str(self.owner.id))]:
            self.assertEqual((await self.client.post(self.base + "/document-reviews", headers=self.auth(self.staff), json=payload)).status_code, 422)
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id); case.status = CaseStatus.CLOSED; await db.commit()
        self.assertEqual((await self.client.post(self.base + "/document-reviews", headers=self.auth(self.staff), json=self.payload())).status_code, 409)
        self.assertEqual((await self.client.get(self.download_path(), headers=self.auth(self.staff))).status_code, 200)

    def test_unicode_exports_and_clear_error_for_unsupported_pdf_script(self):
        pdf = render_document("Fictional test", "Yorùbá — Ẹ káàárọ̀", [], "pdf")
        self.assertIn("Yorùbá", PdfReader(BytesIO(pdf)).pages[0].extract_text())
        with self.assertRaises(ValueError): render_document("Test", "中文", [], "pdf")
        self.assertTrue(render_document("Test", "中文", [], "docx").startswith(b"PK"))

    async def test_lawyer_classification_corrections_are_versioned_and_exported(self):
        original=self.record.result['possible_violations'][0]['category']
        source=self.record.result['retrieved_sources'][0]['source_id']
        corrections=[{'category':'Fictional reviewed contact classification','reasoning':'Lawyer review of the fictional report.','uncertainties':['Confirm the dates.'],'source_ids':[source]}]
        payload=self.payload(document_type='case_summary',reviewed_violations=corrections,notes='Corrected the fictional classification after review.')
        blocked=await self.client.post(self.base+'/document-reviews',headers=self.auth(self.staff),json=payload)
        self.assertEqual(blocked.status_code,403,blocked.text)
        saved=await self.client.post(self.base+'/document-reviews',headers=self.auth(self.lawyer),json=payload)
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual(saved.json()['reviewed_violations'],corrections)
        listed=(await self.client.get('/review/legal/cases',headers=self.auth(self.lawyer))).json()
        self.assertEqual(listed['items'][0]['reviewed_issue'],corrections[0]['category'])
        detail=(await self.client.get(f'/review/legal/cases/{self.case_id}',headers=self.auth(self.lawyer))).json()
        self.assertEqual(detail['reviews']['case_summary']['reviewed_violations'],corrections)
        workspace=(await self.client.get(self.base+'/documents',headers=self.auth(self.lawyer))).json()
        summary=next(d for d in workspace['documents'] if d['type']=='case_summary')
        self.assertIn(corrections[0]['category'],summary['text'])
        self.assertNotIn('Suggested violations — tentative',summary['text'])
        self.assertIn('Lawyer-reviewed classifications',summary['text'])
        for kind in ['docx','pdf']:
            download=await self.client.get(self.download_path(kind='case_summary',format=kind,review_id=saved.json()['id']),headers=self.auth(self.lawyer))
            self.assertEqual(download.status_code,200,download.text if download.status_code!=200 else '')
            text='\n'.join(p.text for p in Document(BytesIO(download.content)).paragraphs) if kind=='docx' else '\n'.join(p.extract_text() for p in PdfReader(BytesIO(download.content)).pages)
            self.assertIn(corrections[0]['category'],text)
        async with self.sessions() as db:
            record=await db.get(CaseAssessment,self.record.id)
            self.assertEqual(record.result['possible_violations'][0]['category'],original)
        self.assertEqual((await self.client.post(self.base+'/document-reviews',headers=self.auth(self.lawyer),json=payload)).status_code,409)
        # A later ordinary document review preserves the structured corrections.
        follow=await self.client.post(self.base+'/document-reviews',headers=self.auth(self.lawyer),json=self.payload(document_type='case_summary',expected_review_id=saved.json()['id']))
        self.assertEqual(follow.status_code,200,follow.text)
        self.assertEqual(follow.json()['reviewed_violations'],corrections)
        self.assertIn(corrections[0]['category'],follow.json()['document_text'])

    async def test_classification_rejects_unknown_sources_and_allows_reasoned_empty_review(self):
        item={'category':'Fictional category','reasoning':'Fictional review','uncertainties':[],'source_ids':['invented-source']}
        payload=self.payload(document_type='case_summary',reviewed_violations=[item],notes='Fictional correction')
        self.assertEqual((await self.client.post(self.base+'/document-reviews',headers=self.auth(self.lawyer),json=payload)).status_code,422)
        self.assertEqual((await self.client.post(self.base+'/document-reviews',headers=self.auth(self.lawyer),json={**payload,'reviewed_violations':[],'notes':''})).status_code,422)
        saved=await self.client.post(self.base+'/document-reviews',headers=self.auth(self.lawyer),json={**payload,'reviewed_violations':[]})
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertIn('No violations identified',saved.json()['document_text'])
        self.assertEqual(saved.json()['reviewed_violations'],[])
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.assigned_lawyer_id=None;await db.commit()
        self.assertEqual((await self.client.post(self.base+'/document-reviews',headers=self.auth(self.lawyer),json=payload)).status_code,404)
