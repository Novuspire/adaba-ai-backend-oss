from datetime import datetime
import unittest
from uuid import uuid4
from unittest.mock import patch
import httpx
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from includes.utils.database import Base, auto_discover_models, get_db
from includes.utils.security import create_access_token
from includes.services.storage.memory import MemoryStorageService
from main import app
from users.models.users import User
from assets.models.assets import Asset
from cases.models.cases import Case, CaseEvidence
from triage.models import TriageJob
from cases.consent import CONSENT_VERSION
from cases.models.timeline_suggestion import TimelineSuggestionRun
from cases.models.transcription import TranscriptionJob
from configs.triage import TriageSettings


class ReportWizardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        auto_discover_models()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db:
            user = User(email="fictional-survivor@example.invalid", role="survivor")
            stranger = User(email="stranger@example.invalid", role="survivor")
            db.add_all([user, stranger])
            await db.commit()
            self.user_id, self.stranger_id = user.id, stranger.id
        async def test_database():
            async with self.sessions() as db:
                try:
                    yield db
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise
        app.dependency_overrides[get_db] = test_database
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
            headers={"Authorization": "Bearer " + create_access_token(subject=str(self.user_id))})
        self.case_id = str(uuid4())
        self.payload = {"testimony": "This fictional report describes repeated unwanted messages.", "happened_at": None,
            "platforms": ["WhatsApp"], "involved_people": "A person I do not know", "is_recurring": "yes", "share_with_lawyer": False, "story_confirmed": True}
        self.settings = TriageSettings(_env_file=None, provider="bedrock", enabled=True, allowed_user_ids={self.user_id},
            library_id="fictional", library_version="1", knowledge_base_id="TESTSTORE0", source_s3_prefix="s3://fictional-library/")
        self.storage = MemoryStorageService()

    async def asyncTearDown(self):
        app.dependency_overrides.clear()
        await self.client.aclose()
        await self.engine.dispose()

    async def consent(self, *, assessment=True, case_id=None):
        response = await self.client.post("/case-consents", json={"version": CONSENT_VERSION,
            "caseId": str(case_id or self.case_id), "encryptedStorage": True, "editBeforeSubmission": True,
            "legalSupportSharing": True, "aiTimelineProcessing": False, "aiCaseAssessment": assessment})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertIsNotNone(datetime.fromisoformat(response.json()["date_added"]).tzinfo)

    async def allow_transcription(self, case_id):
        response = await self.client.post("/case-consents/transcription", json={"caseId": str(case_id)})
        self.assertEqual(response.status_code, 201, response.text)

    async def test_declining_ai_reaches_staff_for_manual_review_without_ai_jobs(self):
        other_draft = uuid4()
        manual = {**self.payload, "testimony": "[FICTIONAL TEST] I received unwanted messages."}
        await self.consent(assessment=False)
        await self.consent(case_id=other_draft)  # A newer opt-in cannot authorize this report.
        choices = await self.client.get(f"/case-consents/{self.case_id}")
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertEqual(choices.json(), {"aiCaseAssessment": False, "aiTimelineProcessing": False})
        self.assertEqual(choices.headers["cache-control"], "private, no-store")
        opted_in = await self.client.get(f"/case-consents/{other_draft}")
        self.assertTrue(opted_in.json()["aiCaseAssessment"])
        stranger = {"Authorization": "Bearer " + create_access_token(subject=str(self.stranger_id))}
        self.assertEqual((await self.client.get(f"/case-consents/{self.case_id}", headers=stranger)).status_code, 404)
        path = f"/cases/{self.case_id}"
        saved = await self.client.put(f"/case-reports/{self.case_id}", json=manual)
        self.assertEqual(saved.status_code, 200, saved.text)
        upload = await self.client.post(f"/transcriptions?recording_id={uuid4()}&chunk_index=0&case_id={self.case_id}", content=b"unused")
        self.assertEqual(upload.status_code, 409)
        with patch("cases.routers.mutations.get_triage_settings", return_value=self.settings), patch("cases.routers.mutations.wake_worker") as wake:
            submitted = await self.client.post(path + "/submit")
            self.assertEqual(submitted.status_code, 200, submitted.text)
            self.assertFalse(submitted.json()["lawyer_sharing_allowed"])
            wake.assert_not_called()
        async with self.sessions() as db:
            staff = User(email="fictional-staff@example.invalid", role="organisation")
            db.add(staff)
            await db.commit()
        auth = {"Authorization": "Bearer " + create_access_token(subject=str(staff.id))}
        received = await self.client.get("/review/organisation/cases?filter=unassigned", headers=auth)
        self.assertEqual(received.status_code, 200, received.text)
        item, = received.json()["items"]
        self.assertEqual(item["id"], self.case_id)
        self.assertEqual(item["status"], "submitted")
        self.assertIsNone(item["summary"])
        self.assertIsNone(item["case_snapshot"])
        self.assertEqual(item["summary_status"], "human_review_only")
        self.assertEqual(item["assessment_status"], "not_requested")
        with patch("cases.review.get_triage_settings", return_value=self.settings):
            retry = await self.client.post(f"/review/cases/{self.case_id}/triage", headers=auth)
            self.assertEqual(retry.status_code, 409, retry.text)
            self.assertIn("has not opted in", retry.json()["detail"])
        async with self.sessions() as db:
            for table in (TriageJob, TranscriptionJob, TimelineSuggestionRun):
                self.assertEqual(await db.scalar(select(func.count()).select_from(table)), 0)

    async def test_complete_http_wizard_path_with_retry_upload_and_submit(self):
        url = "/case-reports/" + self.case_id
        self.assertEqual((await self.client.put(url, json=self.payload)).status_code, 409)
        await self.consent()
        for _ in range(2):
            response = await self.client.put(url, json=self.payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["testimonies"][0]["date"], None)
            self.assertFalse(response.json()["lawyer_sharing_allowed"])
            self.assertIsNotNone(datetime.fromisoformat(response.json()["date_added"]).tzinfo)
            testimony_id = response.json()["testimonies"][0]["id"]
        evidence_id = str(uuid4())
        with (
            patch("cases.routers.mutations.get_storage_service", return_value=self.storage),
            patch("cases.routers.mutations.storage_settings.evidence_bucket", "fictional-evidence-vault"),
        ):
            for _ in range(2):
                response = await self.client.post(f"/cases/{self.case_id}/evidences", data={"client_id": evidence_id,
                    "context": "A fictional screenshot of the messages"}, files={"file": ("example.png", b"fictional image bytes", "image/png")})
                self.assertEqual(response.status_code, 201, response.text)
                self.assertEqual(response.json()["id"], evidence_id)
            changed = await self.client.post(f"/cases/{self.case_id}/evidences", data={"client_id": evidence_id,
                "context": "different"}, files={"file": ("example.png", b"fictional image bytes", "image/png")})
            self.assertEqual(changed.status_code, 409)
        with patch("cases.routers.mutations.get_triage_settings", return_value=self.settings):
            for _ in range(2):
                response = await self.client.post(f"/cases/{self.case_id}/submit")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], "submitted")
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(Case)), 1)
            self.assertEqual(await db.scalar(select(func.count()).select_from(CaseEvidence)), 1)
            self.assertEqual(await db.scalar(select(func.count()).select_from(TriageJob)), 1)
            evidence = await db.scalar(select(CaseEvidence))
            asset = await db.get(Asset, evidence.media_id)
            self.assertEqual(asset.bucket, "fictional-evidence-vault")
            self.assertIsNone(asset.url)
            job = await db.scalar(select(TriageJob))
            self.assertIn("A person I do not know", job.snapshot["report_text"].values())
            self.assertIn(evidence_id, job.snapshot["unprocessed_evidence_ids"])
        self.assertEqual((await self.client.put(url, json=self.payload)).status_code, 409)
        self.assertEqual((await self.client.delete(f"/cases/{self.case_id}/evidences/{evidence_id}")).status_code, 409)
        self.assertEqual((await self.client.patch(f"/cases/{self.case_id}/testimonies/{testimony_id}", data={"text": "changed"})).status_code, 409)
        self.assertEqual((await self.client.delete(f"/cases/{self.case_id}/testimonies/{testimony_id}")).status_code, 409)
        status = await self.client.get(f"/cases/{self.case_id}/triage-status")
        self.assertEqual(status.json()["status"], "queued")
        stranger_token = create_access_token(subject=str(self.stranger_id))
        self.assertEqual((await self.client.get(f"/cases/{self.case_id}", headers={"Authorization": "Bearer " + stranger_token})).status_code, 404)

    async def test_profile_alias_changes_apply_to_existing_and_new_reports(self):
        signup = await self.client.post("/auth/signup", json={
            "email": "fictional-alias@example.com", "password": "fictional-pass",
            "first_name": "Private", "last_name": "Name", "survivor_alias": "  Riverbird  ",
        })
        self.assertEqual(signup.status_code, 201, signup.text)
        self.assertEqual(signup.json()["user"]["survivor_alias"], "Riverbird")
        self.client.headers["Authorization"] = "Bearer " + signup.json()["access_token"]
        case_ids = (self.case_id, str(uuid4()))
        for case_id in case_ids:
            if case_id == case_ids[1]:
                updated = await self.client.patch('/users/me', json={'survivor_alias': 'Bluebird'})
                self.assertEqual(updated.status_code, 200, updated.text)
            await self.consent(assessment=False, case_id=case_id)
            saved = await self.client.put(f"/case-reports/{case_id}", json={
                **self.payload, "intake_context": {"preferred_name": "A different alias"},
                "expected_intake_version": 0,
            })
            self.assertEqual(saved.status_code, 200, saved.text)
            submitted = await self.client.post(f"/cases/{case_id}/submit")
            self.assertEqual(submitted.status_code, 200, submitted.text)
        async with self.sessions() as db:
            staff = User(email="alias-review-staff@example.com", role="organisation")
            db.add(staff)
            await db.commit()
        received = await self.client.get("/review/organisation/cases", headers={
            "Authorization": "Bearer " + create_access_token(subject=str(staff.id)),
        })
        self.assertEqual(received.status_code, 200, received.text)
        aliases = {item["id"]: item["alias"] for item in received.json()["items"]}
        self.assertEqual(aliases, dict.fromkeys(case_ids, "Bluebird"))

    async def test_reload_restores_story_and_partial_evidence(self):
        await self.consent()
        await self.client.put("/case-reports/" + self.case_id, json=self.payload)
        link = "https://example.invalid/fictional-evidence"
        response = await self.client.post(f"/cases/{self.case_id}/evidences", data={"client_id": str(uuid4()), "link": link})
        self.assertEqual(response.status_code, 201, response.text)
        loaded = await self.client.get(f"/cases/{self.case_id}")
        self.assertEqual(loaded.status_code, 200)
        self.assertEqual(loaded.json()["testimonies"][0]["text"], self.payload["testimony"])
        self.assertEqual(loaded.json()["evidences"][0]["link"], link)
        self.assertEqual(loaded.json()["status"], "draft")

    async def test_draft_autosave_receipts_and_evidence_context_are_private_and_versioned(self):
        await self.consent(assessment=False)
        draft_path = f'/case-reports/{self.case_id}'
        saved = await self.client.put(draft_path, json={**self.payload, 'story_confirmed': False, 'expected_story_version': 0})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['story_version'], 1)
        self.assertEqual(saved.json()['intake_version'], 0)
        again = await self.client.put(draft_path, json={**self.payload, 'story_confirmed': False, 'expected_story_version': 1})
        self.assertEqual(again.json()['story_version'], 2)
        evidence = await self.client.post(f'/cases/{self.case_id}/evidences', data={
            'client_id': str(uuid4()), 'link': 'https://example.com/fictional-evidence'})
        self.assertEqual(evidence.status_code, 201, evidence.text)
        path = f'/cases/{self.case_id}/evidences/{evidence.json()["id"]}'
        edited = await self.client.patch(path, json={'context': 'Fictional screenshot context', 'expected_context': ''})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()['context'], 'Fictional screenshot context')
        retry = await self.client.patch(path, json={'context': 'Fictional screenshot context', 'expected_context': ''})
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual((await self.client.patch(path, json={'context': 'Stale edit', 'expected_context': ''})).status_code, 409)
        stranger = {'Authorization': 'Bearer ' + create_access_token(subject=str(self.stranger_id))}
        self.assertEqual((await self.client.patch(path, headers=stranger, json={'context': 'Other edit', 'expected_context': 'Fictional screenshot context'})).status_code, 404)
        loaded = (await self.client.get(f'/cases/{self.case_id}')).json()
        self.assertEqual(loaded['status'], 'draft')
        self.assertEqual(loaded['evidences'][0]['context'], 'Fictional screenshot context')
        await self.client.put(draft_path, json={**self.payload, 'expected_story_version': 2})
        submitted = await self.client.post(f'/cases/{self.case_id}/submit')
        self.assertEqual(submitted.status_code, 200, submitted.text)
        self.assertEqual((await self.client.patch(path, json={'context': 'After submission', 'expected_context': 'Fictional screenshot context'})).status_code, 409)

    async def test_survivor_can_return_and_add_evidence_after_submission(self):
        await self.consent()
        await self.client.put("/case-reports/" + self.case_id, json=self.payload)
        with patch("cases.routers.mutations.get_triage_settings", return_value=self.settings):
            submitted = await self.client.post(f"/cases/{self.case_id}/submit")
        self.assertEqual(submitted.status_code, 200, submitted.text)
        self.assertEqual(submitted.json()["evidences"], [])
        evidence_url = f"/cases/{self.case_id}/evidences"
        evidence_id = str(uuid4())
        with patch("cases.routers.mutations.get_storage_service", return_value=self.storage):
            for _ in range(2):
                saved = await self.client.post(evidence_url, data={"client_id": evidence_id,
                    "context": "Uploaded after returning to the dashboard"},
                    files={"file": ("later.png", b"fictional screenshot", "image/png")})
                self.assertEqual(saved.status_code, 201, saved.text)
            stranger = await self.client.post(evidence_url, data={"link": "https://example.invalid/other"},
                headers={"Authorization": "Bearer " + create_access_token(subject=str(self.stranger_id))})
            self.assertEqual(stranger.status_code, 404)
        loaded = await self.client.get(f"/cases/{self.case_id}")
        self.assertEqual(loaded.json()["status"], "submitted")
        self.assertEqual(len(loaded.json()["evidences"]), 1)
        self.assertEqual(loaded.json()["evidences"][0]["id"], evidence_id)
        async with self.sessions() as db:
            job = await db.scalar(select(TriageJob))
            self.assertNotIn(evidence_id, job.snapshot["unprocessed_evidence_ids"])
