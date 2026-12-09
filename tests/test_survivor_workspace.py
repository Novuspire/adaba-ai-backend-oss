import unittest
from uuid import uuid4
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
import test_preparation_documents as fixtures
from cases.models.cases import Case, CaseEvidence, CaseDocument
from assets.models.assets import Asset

class SurvivorWorkspaceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown = fixtures.PreparationDocumentTests.asyncTearDown
    auth = fixtures.PreparationDocumentTests.auth

    async def test_owner_sees_assignment_without_internal_assessment_or_contact_details(self):
        path = f'/cases/{self.case_id}/survivor-workspace'
        response = await self.client.get(path, headers=self.auth(self.owner))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(set(response.json()), {'alias', 'advisor', 'submitted_at', 'status', 'status_text', 'lawyer_reviewed', 'action_needed', 'latest_update', 'case_snapshot', 'summary_status'})
        self.assertIsNone(response.json()['case_snapshot'])
        self.assertEqual(response.json()['summary_status'], 'human_review_only')
        self.assertEqual(response.json()['alias'], 'Survivor FICTIONAL-DOCS')
        self.assertEqual(set(response.json()['advisor']), {'name', 'average_reply_minutes'})
        self.assertEqual(response.headers['cache-control'], 'private, no-store')
        for actor in (self.staff, self.lawyer, self.other):
            self.assertEqual((await self.client.get(path, headers=self.auth(actor))).status_code, 404)

    async def test_latest_message_is_safe_and_reassignment_refreshes(self):
        from users.models.users import User
        path = f'/cases/{self.case_id}'
        token = (await self.client.get(path+'/communication', headers=self.auth(self.lawyer))).json()['assignment_token']
        sent = await self.client.post(path+'/communication', headers=self.auth(self.lawyer), json={'assignment_token': token, 'request_id': str(uuid4()), 'content': 'PRIVATE FICTIONAL MESSAGE'})
        self.assertEqual(sent.status_code, 201, sent.text)
        data = (await self.client.get(path+'/survivor-workspace', headers=self.auth(self.owner))).json()
        self.assertEqual(data['latest_update']['text'], 'Your assigned lawyer sent you a message.')
        self.assertNotIn('PRIVATE FICTIONAL MESSAGE', str(data))
        async with self.sessions() as db:
            replacement = User(email='replacement-preview@example.com', first_name='Replacement', last_name='Lawyer', role='lawyer')
            db.add(replacement); await db.flush()
            case = await db.get(Case, self.case_id)
            case.assigned_lawyer_id = replacement.id; case.assignment_revision = str(uuid4()); case.status = 'court_ready'
            await db.commit()
        data = (await self.client.get(path+'/survivor-workspace', headers=self.auth(self.owner))).json()
        self.assertEqual(data['advisor']['name'], 'Replacement Lawyer')
        self.assertEqual(data['status'], 'court_ready')
        self.assertNotEqual(data['latest_update']['text'], 'Your assigned lawyer sent you a message.')

    async def test_files_require_case_ownership_and_membership(self):
        async with self.sessions() as db:
            asset = Asset(original_filename='fictional.pdf', mime_type='application/pdf', storage_key='private/test', provider='memory', bucket='test')
            alien = Asset(original_filename='other.pdf', mime_type='application/pdf', storage_key='private/other', provider='memory')
            db.add_all([asset, alien]); await db.flush()
            db.add(CaseEvidence(case_id=self.case_id, variant='document', media_id=asset.id))
            await db.commit()
            asset_id, alien_id = asset.id, alien.id
        service = SimpleNamespace(download=AsyncMock(return_value=SimpleNamespace(success=True, content=b'%PDF fictional')))
        with patch('cases.survivor_workspace.get_storage_service', return_value=service):
            base = f'/cases/{self.case_id}/files/'
            response = await self.client.get(base + str(asset_id), headers=self.auth(self.owner))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.content, b'%PDF fictional')
            self.assertIn('attachment;', response.headers['content-disposition'])
            for actor in (self.staff, self.lawyer, self.other):
                self.assertEqual((await self.client.get(base + str(asset_id), headers=self.auth(actor))).status_code, 404)
            self.assertEqual((await self.client.get(base + str(alien_id), headers=self.auth(self.owner))).status_code, 404)
            self.assertEqual(service.download.await_count, 1)

    async def test_unassigned_and_shared_document_empty_states_are_real(self):
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id); case.assigned_lawyer_id = None; await db.commit()
        response = await self.client.get(f'/cases/{self.case_id}/survivor-workspace', headers=self.auth(self.owner))
        self.assertIsNone(response.json()['advisor'])
        report = (await self.client.get(f'/cases/{self.case_id}', headers=self.auth(self.owner))).json()
        self.assertEqual(report['documents'], [])
        self.assertNotIn('case_preparation', report)
