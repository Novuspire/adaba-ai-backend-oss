"""Fictional isolated HTTP tests; no live database or model calls."""
import unittest
from sqlalchemy import select
from uuid import UUID
from cases.models.cases import Case, Testimony
from cases.models.story import StoryRevision
from cases.models.lawyer_workspace import TestimonyReview
import test_preparation_documents as fixtures
from triage.queue import utcnow

class StoryRevisionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown = fixtures.PreparationDocumentTests.asyncTearDown
    auth = fixtures.PreparationDocumentTests.auth

    async def seed_story(self):
        async with self.sessions() as db:
            db.add(Testimony(case_id=self.case_id, user_id=self.owner.id, text='Original fictional account.'))
            db.add(TestimonyReview(case_id=self.case_id, reviewer_id=self.lawyer.id, version=1,
                private_notes='Private lawyer note', reviewed_at=utcnow()))
            await db.commit()

    async def test_private_resume_publish_and_preserved_original(self):
        await self.seed_story()
        path = f'/cases/{self.case_id}/story'
        public_before = (await self.client.get(path, headers=self.auth(self.staff))).json()
        payload = dict(expected_version=0, text='Original fictional account. More remembered later.', kind='addition', confirm=False)
        saved = await self.client.put(path, headers=self.auth(self.owner), json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['version'], 2)
        self.assertEqual(saved.json()['pending_text'], payload['text'])
        for actor in (self.staff, self.lawyer):
            shared = (await self.client.get(path, headers=self.auth(actor))).json()
            self.assertNotIn('More remembered later', str(shared))
            self.assertIsNone(shared['pending_text'])
            # The legacy original was preserved as an immutable confirmed version.
            self.assertEqual(shared['history'][0]['text'], public_before['current_text'])
            self.assertTrue(shared['confirmed'])
        self.assertEqual((await self.client.get(path, headers=self.auth(self.other))).status_code, 404)
        for actor in (self.staff, self.lawyer, self.other):
            self.assertEqual((await self.client.put(path, headers=self.auth(actor), json=payload)).status_code, 404)
        # Private edits leave generated documents and previous review valid.
        docs = await self.client.get(self.base+'/documents', headers=self.auth(self.lawyer))
        self.assertEqual(docs.json()['status'], 'complete')
        payload.update(expected_version=2, confirm=True)
        result = await self.client.put(path, headers=self.auth(self.owner), json=payload)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIsNone(result.json()['pending_text'])
        self.assertEqual(result.json()['current_text'], payload['text'])
        self.assertEqual((await self.client.put(path, headers=self.auth(self.owner), json=payload)).status_code, 409)
        for actor in (self.staff, self.lawyer):
            self.assertIn('More remembered later', (await self.client.get(path, headers=self.auth(actor))).text)
        for actor, path in ((self.staff, '/review/organisation/cases'), (self.lawyer, '/review/legal/cases')):
            listing = await self.client.get(path, headers=self.auth(actor))
            self.assertEqual(listing.status_code, 200, listing.text)
            item = next(item for item in listing.json()['items'] if item['id'] == str(self.case_id))
            self.assertIsNone(item['summary'])
            self.assertIsNone(item['case_snapshot'])
            if actor == self.lawyer: self.assertFalse(item['draft_ready'])
        docs = (await self.client.get(self.base+'/documents', headers=self.auth(self.lawyer))).json()
        self.assertEqual(docs['error_code'], 'story_changed')
        self.assertEqual(docs['documents'], [])
        progress = await self.client.get(f'/cases/{self.case_id}/triage-status', headers=self.auth(self.owner))
        self.assertEqual(progress.json()['status'], 'not_requested')
        self.assertEqual((await self.client.get(self.download_path(), headers=self.auth(self.lawyer))).status_code, 409)
        async with self.sessions() as db:
            versions = (await db.scalars(select(StoryRevision).order_by(StoryRevision.version))).all()
            self.assertEqual([v.version for v in versions], [1,2,3])
            self.assertEqual(versions[0].text, 'Original fictional account.')
            review = await db.scalar(select(TestimonyReview))
            self.assertIsNone(review.reviewed_at)
            self.assertEqual(review.private_notes, 'Private lawyer note')
        notification = await self.client.get('/workspace/notifications?dashboard=organisation', headers=self.auth(self.staff))
        self.assertEqual(notification.status_code, 200, notification.text)
        self.assertIn(str(self.case_id), notification.text)

    download_path = fixtures.PreparationDocumentTests.download_path

    async def test_private_timeline_draft_and_shared_confirmation(self):
        path=f'/cases/{self.case_id}/timeline'
        start=(await self.client.get(path, headers=self.auth(self.owner))).json()
        payload=dict(expected_version=0, assessment_id=start['assessment_id'], status='private_draft', events=[
            dict(id='one', text='Fictional incident', reported_time='Early January', order_uncertain=True)])
        saved=await self.client.put(path, headers=self.auth(self.owner), json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        owner=(await self.client.get(path, headers=self.auth(self.owner))).json()
        self.assertEqual(owner['status'],'private_draft')
        for actor in (self.staff,self.lawyer):
            self.assertNotIn('Fictional incident',(await self.client.get(path,headers=self.auth(actor))).text)
        payload.update(expected_version=1,status='survivor_confirmed')
        result=await self.client.put(path,headers=self.auth(self.owner),json=payload)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['ordering_confidence'],'uncertain')
        for actor in (self.staff,self.lawyer):
            self.assertIn('Fictional incident',(await self.client.get(path,headers=self.auth(actor))).text)
        # No claim of certainty is forced by confirmation.
        self.assertTrue(result.json()['events'][0]['order_uncertain'])

    async def test_closed_case_and_invalid_content(self):
        path=f'/cases/{self.case_id}/story'
        payload=dict(expected_version=0,text='  ',kind='addition',confirm=True)
        self.assertEqual((await self.client.put(path,headers=self.auth(self.owner),json=payload)).status_code,422)
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.status='closed';await db.commit()
        payload['text']='Fictional addition'
        self.assertEqual((await self.client.put(path,headers=self.auth(self.owner),json=payload)).status_code,409)

import test_report_wizard as wizard_fixtures
from unittest.mock import patch

class StoryWizardTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = wizard_fixtures.ReportWizardTests.asyncSetUp
    asyncTearDown = wizard_fixtures.ReportWizardTests.asyncTearDown
    consent = wizard_fixtures.ReportWizardTests.consent

    async def test_saved_unconfirmed_story_cannot_be_submitted_or_bypassed(self):
        await self.consent()
        payload={**self.payload,'story_confirmed':False,'expected_story_version':0}
        path='/case-reports/'+self.case_id
        result=await self.client.put(path,json=payload)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual((await self.client.post(f'/cases/{self.case_id}/submit')).status_code,409)
        payload.update(story_confirmed=True,expected_story_version=1)
        self.assertEqual((await self.client.put(path,json=payload)).status_code,200)
        # Any older draft-edit endpoint must not bypass confirmation of changed words.
        async with self.sessions() as db:
            primary=await db.scalar(select(Testimony).where(Testimony.case_id==UUID(self.case_id)))
            primary.text='Changed after confirmation.'
            await db.commit()
        self.assertEqual((await self.client.post(f'/cases/{self.case_id}/submit')).status_code,409)
        payload.update(testimony='Changed after confirmation.',expected_story_version=2)
        self.assertEqual((await self.client.put(path,json=payload)).status_code,200)
        with patch('cases.routers.mutations.get_triage_settings',return_value=self.settings):
            result=await self.client.post(f'/cases/{self.case_id}/submit')
        self.assertEqual(result.status_code,200,result.text)
