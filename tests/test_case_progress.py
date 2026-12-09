import unittest
from uuid import uuid4
from sqlalchemy import select
import test_preparation_documents as fixtures
from cases.models.cases import Case, CaseEvidence
from cases.models.triage import LawyerAssignmentReview
from system.models.audit import AuditLog

class CaseProgressTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown = fixtures.PreparationDocumentTests.asyncTearDown
    auth = fixtures.PreparationDocumentTests.auth

    async def state(self, actor=None):
        return await self.client.get(f'{self.base}/progress', headers=self.auth(actor or self.lawyer))

    async def change(self, action, actor=None, **extra):
        actor = actor or self.lawyer
        current = (await self.state(actor)).json()
        return await self.client.post(f'{self.base}/progress', headers=self.auth(actor), json={
            'request_id': str(uuid4()), 'action': action, 'expected_updated_at': current.get('updated_at', '2026-01-01T00:00:00Z'),
            'note': 'FICTIONAL TEST: reviewed next steps with the survivor.', **extra})

    async def test_attention_has_own_flag_and_requires_explicit_review_to_clear(self):
        for actor in [self.owner, self.other]:
            self.assertEqual((await self.state(actor)).status_code, 404)
        created = await self.change('request_information')
        self.assertEqual(created.status_code, 200, created.text)
        self.assertTrue(created.json()['action_needed'])
        self.assertEqual(created.json()['status'], 'lawyer_assigned')
        owner = await self.client.get(f'/cases/{self.case_id}/survivor-workspace', headers=self.auth(self.owner))
        self.assertTrue(owner.json()['action_needed'])
        self.assertIn('FICTIONAL TEST', owner.json()['latest_update']['text'])
        cleared = await self.change('clear_attention')
        self.assertEqual(cleared.status_code, 200, cleared.text)
        self.assertFalse(cleared.json()['action_needed'])

    async def test_close_retry_reopen_and_stale_write(self):
        current = (await self.state()).json()
        payload = {'request_id': str(uuid4()), 'action': 'close', 'expected_updated_at': current['updated_at'], 'note': 'FICTIONAL TEST: survivor requested closure.'}
        url = f'{self.base}/progress'
        for _ in range(2):
            closed = await self.client.post(url, headers=self.auth(self.lawyer), json=payload)
            self.assertEqual(closed.status_code, 200, closed.text)
            self.assertEqual(closed.json()['status'], 'closed')
        stale = await self.client.post(url, headers=self.auth(self.staff), json={**payload, 'request_id': str(uuid4()), 'action': 'reopen'})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual((await self.change('reopen')).status_code, 409)
        reopened = await self.change('reopen', self.staff)
        self.assertEqual(reopened.status_code, 200, reopened.text)
        self.assertEqual(reopened.json()['status'], 'lawyer_assigned')
        async with self.sessions() as db:
            rows = (await db.scalars(select(AuditLog).where(AuditLog.details['progress_request_id'].as_string() == payload['request_id']))).all()
            self.assertEqual(len(rows), 1)

    async def test_court_readiness_requires_actual_review_and_human_document_confirmation(self):
        self.assertEqual((await self.change('mark_court_ready', documents_reviewed=True)).status_code, 409)
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            case.status = 'evidence_verified'
            db.add(CaseEvidence(case_id=case.id, variant='link', link='https://example.invalid/fictional', status='accepted'))
            await db.commit()
        self.assertEqual((await self.change('mark_court_ready', documents_reviewed=True)).status_code, 409)
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            db.add(LawyerAssignmentReview(case_id=case.id, reviewer_id=self.lawyer.id, assignment_revision=case.assignment_revision, case_hash_key=case.case_hash or ''))
            await db.commit()
        self.assertEqual((await self.change('mark_court_ready')).status_code, 409)
        ready = await self.change('mark_court_ready', documents_reviewed=True)
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertEqual(ready.json()['status'], 'court_ready')
        owner = await self.client.get(f'/cases/{self.case_id}/survivor-workspace', headers=self.auth(self.owner))
        self.assertIn('Court ready', owner.json()['status_text'])

    async def test_shared_material_changes_remove_court_ready_but_private_drafts_do_not(self):
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            case.status = 'court_ready'
            await db.commit()
        path = f'/cases/{self.case_id}/story'
        payload = {'expected_version': 0, 'text': 'FICTIONAL TEST: A new account detail.', 'kind': 'addition', 'confirm': False}
        saved = await self.client.put(path, headers=self.auth(self.owner), json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual((await self.state()).json()['status'], 'court_ready')
        payload.update(expected_version=saved.json()['version'], confirm=True)
        shared = await self.client.put(path, headers=self.auth(self.owner), json=payload)
        self.assertEqual(shared.status_code, 200, shared.text)
        self.assertEqual((await self.state()).json()['status'], 'lawyer_assigned')
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            case.status = 'court_ready'
            await db.commit()
        path = f'/cases/{self.case_id}/timeline'
        current = (await self.client.get(path, headers=self.auth(self.owner))).json()
        payload = {'expected_version': current['version'], 'assessment_id': current['assessment_id'], 'status': 'private_draft',
            'events': [{'id': 'fictional', 'text': 'FICTIONAL TEST: remembered event', 'reported_time': 'Last month'}]}
        saved = await self.client.put(path, headers=self.auth(self.owner), json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual((await self.state()).json()['status'], 'court_ready')
        payload.update(expected_version=saved.json()['version'], status='survivor_confirmed')
        shared = await self.client.put(path, headers=self.auth(self.owner), json=payload)
        self.assertEqual(shared.status_code, 200, shared.text)
        self.assertEqual((await self.state()).json()['status'], 'lawyer_assigned')
