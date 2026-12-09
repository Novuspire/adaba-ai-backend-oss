import unittest
from unittest.mock import patch

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cases.models.cases import Case, CaseEvidence, CaseStatus, Testimony
from cases.models.triage import CaseConsent
from includes.utils.database import Base, auto_discover_models, get_db
from includes.utils.security import create_access_token
from main import app
from users.models.users import User
from users.models.lawyer_profile import LawyerProfile
from datetime import datetime, timezone


class IncomingReportsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        auto_discover_models()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db:
            survivor = User(email="survivor@example.invalid", role="survivor", organization_key="digicivic")
            organizer = User(email="organizer@example.invalid", role="organisation", organization_key="digicivic")
            other_organizer = User(email="other@example.invalid", role="organisation", organization_key="other")
            lawyer = User(email="lawyer@example.invalid", role="lawyer", organization_key="digicivic")
            db.add_all([survivor, organizer, other_organizer, lawyer])
            await db.flush()
            db.add(LawyerProfile(user_id=lawyer.id, country='Test Country', city='Test City', professional_title='Lawyer', practising_jurisdiction='TEST', registration_body='Fictional Test Registry', registration_number='TEST-001', verified_at=datetime.now(timezone.utc)))
            consent = CaseConsent(user_id=survivor.id, version="2026-11-15-v2", acknowledgements={"aiAndLawyerReview": True})
            db.add(consent)
            await db.flush()
            incoming = Case(user_id=survivor.id, case_no="TEST-INCOMING", organization_key="digicivic",
                status=CaseStatus.SUBMITTED, submission_consent_id=consent.id, lawyer_sharing_allowed=True)
            draft = Case(user_id=survivor.id, case_no="TEST-DRAFT", organization_key="digicivic", status=CaseStatus.DRAFT)
            other = Case(user_id=survivor.id, case_no="TEST-OTHER", organization_key="other", status=CaseStatus.SUBMITTED)
            assigned = Case(user_id=survivor.id, case_no="TEST-ASSIGNED", organization_key="digicivic",
                status=CaseStatus.LAWYER_ASSIGNED, assigned_lawyer_id=lawyer.id)
            db.add_all([incoming, draft, other, assigned])
            await db.flush()
            db.add_all([Testimony(case_id=incoming.id, user_id=survivor.id, text="Fictional report text."),
                CaseEvidence(case_id=incoming.id, context="Fictional evidence", link="https://example.invalid/evidence")])
            await db.commit()
            self.ids = {"survivor": survivor.id, "organizer": organizer.id,
                "other_organizer": other_organizer.id, "lawyer": lawyer.id}
            self.incoming_id = incoming.id
            self.other_id = other.id

        async def test_database():
            async with self.sessions() as db:
                yield db

        app.dependency_overrides[get_db] = test_database
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self):
        app.dependency_overrides.clear()
        await self.client.aclose()
        await self.engine.dispose()

    def headers(self, role):
        return {"Authorization": "Bearer " + create_access_token(subject=str(self.ids[role]))}

    async def test_organization_receives_only_unassigned_submissions_and_receipt(self):
        response = await self.client.get("/review/cases/incoming?limit=1&offset=0", headers=self.headers("organizer"))
        self.assertEqual(response.status_code, 200, response.text)
        page = response.json()
        self.assertEqual((page["total"], len(page["items"])), (1, 1))
        self.assertEqual(page["items"][0]["case_no"], "TEST-INCOMING")
        self.assertEqual(page["items"][0]["testimony_count"], 1)
        self.assertEqual(page["items"][0]["evidence_count"], 1)
        self.assertTrue(page["items"][0]["consent_recorded"])
        self.assertNotIn("Fictional report text", response.text)
        detail = await self.client.get(f"/review/cases/{self.incoming_id}/intake", headers=self.headers("organizer"))
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["case"]["testimonies"][0]["text"], "Fictional report text.")
        self.assertEqual(detail.json()["submission_consent"]["version"], "2026-11-15-v2")
        self.assertTrue(detail.json()["submission_consent"]["acknowledgements"]["aiAndLawyerReview"])
        empty = await self.client.get("/review/cases/incoming?limit=1&offset=1", headers=self.headers("organizer"))
        self.assertEqual(empty.json()["items"], [])
        self.assertEqual(empty.json()["total"], 1)

    async def test_other_roles_and_organizations_cannot_read_intake(self):
        for role in ("survivor", "lawyer"):
            response = await self.client.get("/review/cases/incoming", headers=self.headers(role))
            self.assertEqual(response.status_code, 403)
            detail = await self.client.get(f"/review/cases/{self.incoming_id}/intake", headers=self.headers(role))
            self.assertEqual(detail.status_code, 404)
        response = await self.client.get("/review/cases/incoming", headers=self.headers("other_organizer"))
        self.assertEqual([item["case_no"] for item in response.json()["items"]], ["TEST-OTHER"])
        detail = await self.client.get(f"/review/cases/{self.incoming_id}/intake", headers=self.headers("other_organizer"))
        self.assertEqual(detail.status_code, 404)

    async def test_configured_developer_can_use_survivor_and_organization_workflows(self):
        with patch.dict("os.environ", {"ADABA_DEVELOPER_ACCESS_ENABLED": "true",
            "ADABA_DEVELOPER_USER_ID": str(self.ids["survivor"]),
            "ADABA_DEVELOPER_ACCESS_EXPIRES_AT": "2099-01-01T00:00:00Z"}):
            listing = await self.client.get("/review/cases/incoming", headers=self.headers("survivor"))
            self.assertEqual(listing.status_code, 200)
            self.assertEqual([item["case_no"] for item in listing.json()["items"]], ["TEST-INCOMING"])
            detail = await self.client.get(f"/review/cases/{self.incoming_id}/intake", headers=self.headers("survivor"))
            self.assertEqual(detail.status_code, 200)
            other_org = await self.client.get(f"/review/cases/{self.other_id}/intake", headers=self.headers("survivor"))
            self.assertEqual(other_org.status_code, 404)
            assignment = await self.client.put(f"/review/cases/{self.incoming_id}/assignment",
                json={"lawyer_id": str(self.ids["lawyer"])}, headers=self.headers("survivor"))
            self.assertEqual(assignment.status_code, 200, assignment.text)
            updated_listing = await self.client.get("/review/cases/incoming", headers=self.headers("survivor"))
            self.assertEqual(updated_listing.json()["items"], [])
            new_draft = await self.client.put("/case-reports/00000000-0000-4000-8000-000000000001",
                json={"testimony": "Fictional developer test report.", "share_with_lawyer": False},
                headers=self.headers("survivor"))
            self.assertEqual(new_draft.status_code, 200, new_draft.text)

    async def test_developer_access_is_off_without_both_server_settings(self):
        for settings in ({"ADABA_DEVELOPER_ACCESS_ENABLED": "false", "ADABA_DEVELOPER_USER_ID": str(self.ids["survivor"]),
                "ADABA_DEVELOPER_ACCESS_EXPIRES_AT": "2099-01-01T00:00:00Z"},
            {"ADABA_DEVELOPER_ACCESS_ENABLED": "true", "ADABA_DEVELOPER_USER_ID": "",
                "ADABA_DEVELOPER_ACCESS_EXPIRES_AT": "2099-01-01T00:00:00Z"},
            {"ADABA_DEVELOPER_ACCESS_ENABLED": "true", "ADABA_DEVELOPER_USER_ID": str(self.ids["survivor"]),
                "ADABA_DEVELOPER_ACCESS_EXPIRES_AT": "2020-01-01T00:00:00Z"}):
            with patch.dict("os.environ", settings):
                response = await self.client.get("/review/cases/incoming", headers=self.headers("survivor"))
                self.assertEqual(response.status_code, 403)
