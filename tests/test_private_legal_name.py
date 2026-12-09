import unittest
from uuid import uuid4

import test_preparation_documents as fixtures
from cases.models.cases import Case
from users.models.users import User


class LegalNameTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown = fixtures.PreparationDocumentTests.asyncTearDown
    auth = fixtures.PreparationDocumentTests.auth

    async def test_share_is_explicit_private_and_revocable(self):
        path = f"/cases/{self.case_id}/legal-name"
        async with self.sessions() as db:
            owner = await db.get(User, self.owner.id)
            owner.first_name, owner.last_name = "Fictional", "Private"
            await db.commit()
        before = await self.client.get(path, headers=self.auth(self.lawyer))
        self.assertIsNone(before.json()["legal_name"])
        owner_headers = self.auth(self.owner)
        consent = (await self.client.get(path, headers=owner_headers)).json()
        self.assertEqual(consent["legal_name"], "Fictional Private")
        shared = await self.client.put(path, headers=owner_headers,
                                       json={"confirmation_token": consent["confirmation_token"]})
        self.assertEqual(shared.status_code, 200, shared.text)
        lawyer_view = await self.client.get(path, headers=self.auth(self.lawyer))
        self.assertEqual(lawyer_view.json()["legal_name"], "Fictional Private")
        self.assertEqual(lawyer_view.headers["Cache-Control"], "private, no-store")
        for actor in (self.staff, self.other):
            self.assertEqual((await self.client.get(path, headers=self.auth(actor))).status_code, 404)
        self.assertEqual((await self.client.delete(path, headers=owner_headers)).status_code, 200)
        self.assertIsNone((await self.client.get(path, headers=self.auth(self.lawyer))).json()["legal_name"])
        await self.client.put(path, headers=owner_headers, json={"confirmation_token": consent["confirmation_token"]})
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            case.assignment_revision = str(uuid4())
            await db.commit()
        attempt = await self.client.put(path, headers=owner_headers,
                                        json={"confirmation_token": consent["confirmation_token"]})
        self.assertEqual(attempt.status_code, 409)
        self.assertIsNone((await self.client.get(path, headers=self.auth(self.lawyer))).json()["legal_name"])

    async def test_legacy_messaging_uses_survivor_alias(self):
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            case.survivor_alias = "River"
            await db.commit()
        created = await self.client.post("/conversations", headers=self.auth(self.owner),
                                         json={"case_id": str(self.case_id), "participant_ids": [str(self.lawyer.id), str(self.staff.id)]})
        self.assertEqual(created.status_code, 201, created.text)
        thread = f"/conversations/{created.json()['id']}"
        posted = await self.client.post(f"{thread}/messages", headers=self.auth(self.owner), data={"content": "Fictional message"})
        self.assertEqual(posted.status_code, 201, posted.text)
        for actor in (self.staff, self.lawyer):
            for route in ("/conversations", thread, f"{thread}/messages"):
                result = await self.client.get(route, headers=self.auth(actor))
                self.assertEqual(result.status_code, 200, result.text)
                self.assertIn("River", result.text)
                self.assertNotIn(self.owner.email, result.text)
        self.assertEqual(posted.json()["sender"]["display_name"], "River")
        self.assertIsNone(posted.json()["sender"]["first_name"])

    async def test_alias_is_consistent_across_dashboards_search_directory_and_messages(self):
        async with self.sessions() as db:
            owner = await db.get(User, self.owner.id)
            owner.first_name, owner.last_name, owner.survivor_alias = 'Private', 'Identity', 'River'
            case = await db.get(Case, self.case_id)
            case.survivor_alias = 'Old alias'
            await db.commit()
        path = f'/cases/{self.case_id}/communication'
        thread = (await self.client.get(path, headers=self.auth(self.owner))).json()
        posted = await self.client.post(path, headers=self.auth(self.owner), json={
            'content': 'Fictional reply', 'assignment_token': thread['assignment_token'], 'request_id': str(uuid4())})
        self.assertEqual(posted.status_code, 201, posted.text)
        self.assertEqual(posted.json()['sender_label'], 'River')
        changed = await self.client.patch('/users/me', headers=self.auth(self.owner), json={'survivor_alias': 'Bluebird'})
        self.assertEqual(changed.status_code, 200, changed.text)
        private_path = f'/cases/{self.case_id}/legal-name'
        receipt = (await self.client.get(private_path, headers=self.auth(self.owner))).json()
        self.assertEqual((await self.client.put(private_path, headers=self.auth(self.owner), json={
            'confirmation_token': receipt['confirmation_token']})).status_code, 200)
        for actor, route in [(self.staff, '/review/organisation/cases'), (self.staff, f'/review/organisation/cases/{self.case_id}'),
                             (self.lawyer, '/review/legal/cases'), (self.lawyer, '/review/legal/dashboard'),
                             (self.staff, '/staff/lawyers'), (self.lawyer, path),
                             (self.owner, f'/cases/{self.case_id}/survivor-workspace'),
                             (self.staff, '/workspace/search?dashboard=organisation&q=Bluebird'),
                             (self.lawyer, '/workspace/search?dashboard=lawyer&q=Bluebird')]:
            result = await self.client.get(route, headers=self.auth(actor))
            self.assertEqual(result.status_code, 200, result.text)
            self.assertIn('Bluebird', result.text, route)
            self.assertNotIn('Private Identity', result.text, route)
            self.assertNotIn(self.owner.email, result.text, route)
        lawyer_thread = (await self.client.get(path, headers=self.auth(self.lawyer))).json()
        self.assertEqual(lawyer_thread['survivor_label'], 'Bluebird')
        self.assertEqual(lawyer_thread['messages'][0]['sender_label'], 'Bluebird')
        async with self.sessions() as db:
            self.assertEqual((await db.get(Case, self.case_id)).survivor_alias, 'Bluebird')
        # Staff cannot create a second, conflicting alias through case intake.
        case = (await self.client.get(f'/review/organisation/cases/{self.case_id}', headers=self.auth(self.staff))).json()
        rejected = await self.client.patch(f'/review/organisation/cases/{self.case_id}/intake', headers=self.auth(self.staff), json={
            'expected_updated_at': case['updated_at'], 'survivor_alias': 'Staff override', 'priority': 'Low'})
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual((await self.client.get(private_path, headers=self.auth(self.lawyer))).json()['legal_name'], 'Private Identity')
        await self.client.patch('/users/me', headers=self.auth(self.owner), json={'survivor_alias': None})
        fallback = (await self.client.get(path, headers=self.auth(self.lawyer))).json()
        self.assertEqual(fallback['survivor_label'], 'Survivor FICTIONAL-DOCS')
        self.assertEqual(fallback['messages'][0]['sender_label'], 'Survivor FICTIONAL-DOCS')
        self.assertNotIn(self.owner.email, str(fallback))
