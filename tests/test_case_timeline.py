import unittest
from sqlalchemy import select
import test_preparation_documents as fixtures
from cases.models.cases import Case
from cases.models.timeline import TimelineRevision
from cases.models.triage import CaseAssessment

class TimelineTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown = fixtures.PreparationDocumentTests.asyncTearDown
    auth = fixtures.PreparationDocumentTests.auth

    async def test_projection_and_access(self):
        path = f'/cases/{self.case_id}/timeline'
        for actor in (self.owner, self.staff, self.lawyer):
            result = await self.client.get(path, headers=self.auth(actor))
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()['can_edit'], actor == self.owner)
            self.assertNotIn('possible_violations', result.text)
            self.assertNotIn('retrieved_sources', result.text)
            self.assertNotIn('clarification_questions', result.text)
            self.assertIn('no-store', result.headers['cache-control'])
        self.assertEqual((await self.client.get(path, headers=self.auth(self.other))).status_code, 404)
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id); case.lawyer_sharing_allowed = False; await db.commit()
        self.assertEqual((await self.client.get(path, headers=self.auth(self.lawyer))).status_code, 404)

    async def test_corrections_confirm_history_and_stale_conflict(self):
        path = f'/cases/{self.case_id}/timeline'
        initial = (await self.client.get(path, headers=self.auth(self.owner))).json()
        payload = dict(expected_version=0, assessment_id=initial['assessment_id'], status='survivor_edited',
            events=[dict(id='one', text='Fictional first event', reported_time='Before the call'),
                    dict(id='two', text='Fictional later event', reported_time=None)])
        for actor in (self.staff, self.lawyer, self.other):
            self.assertEqual((await self.client.put(path, headers=self.auth(actor), json=payload)).status_code, 404)
        result = await self.client.put(path, headers=self.auth(self.owner), json=payload)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['version'], 1)
        self.assertEqual((await self.client.put(path, headers=self.auth(self.owner), json=payload)).status_code, 409)
        payload.update(expected_version=1, status='survivor_confirmed')
        payload['events'].reverse()
        result = await self.client.put(path, headers=self.auth(self.owner), json=payload)
        self.assertEqual(result.json()['ordering_confidence'], 'human_reviewed')
        for actor in (self.staff, self.lawyer):
            current = (await self.client.get(path, headers=self.auth(actor))).json()
            self.assertEqual(current['events'][0]['id'], 'two')
            self.assertEqual(current['status'], 'survivor_confirmed')
        async with self.sessions() as db:
            revisions = (await db.scalars(select(TimelineRevision).order_by(TimelineRevision.version))).all()
            self.assertEqual(len(revisions), 2)
            self.assertEqual(revisions[0].events[0]['id'], 'one')
            record = await db.get(CaseAssessment, self.record.id)
            self.assertNotIn('Fictional first event', str(record.result))
            record.result = {**record.result, 'timeline': []}
            await db.commit()
        self.assertEqual((await self.client.get(path, headers=self.auth(self.owner))).json()['version'], 2)

    async def test_invalid_edits_and_unknown_dates(self):
        path = f'/cases/{self.case_id}/timeline'
        initial = (await self.client.get(path, headers=self.auth(self.owner))).json()
        payload = dict(expected_version=0, assessment_id=initial['assessment_id'], status='survivor_edited', events=[dict(id='one', text='   ', reported_time=None)])
        self.assertEqual((await self.client.put(path, headers=self.auth(self.owner), json=payload)).status_code, 422)
        payload['events'] = [dict(id='one', text='Event with no date', reported_time=None)] * 2
        self.assertEqual((await self.client.put(path, headers=self.auth(self.owner), json=payload)).status_code, 422)
        payload['events'].pop()
        result = await self.client.put(path, headers=self.auth(self.owner), json=payload)
        self.assertIsNone(result.json()['events'][0]['reported_time'])

    async def test_preview_event_fields_private_drafts_and_evidence_membership(self):
        from cases.models.cases import CaseEvidence
        from uuid import uuid4
        path=f'/cases/{self.case_id}/timeline'
        initial=(await self.client.get(path,headers=self.auth(self.owner))).json()
        async with self.sessions() as db:
            evidence=CaseEvidence(case_id=self.case_id,variant='link',link='https://example.com/fictional')
            db.add(evidence);await db.commit();evidence_id=str(evidence.id)
        editor={'incident': {'approximateDate':'last month','time':'morning','platform':'Example platform','title':'Private unfinished incident','description':'Fictional private draft','existingEvidence':evidence_id,'attachments':[]},'responses':{'event-1':'PRIVATE clarification draft'}}
        event={'id':'event-1','text':'Fictional report event','reported_time':'last month','title':'First message','time':'morning','location':'Example platform','evidence_ids':[evidence_id]}
        payload={'expected_version':0,'assessment_id':initial['assessment_id'],'status':'private_draft','editor_state':editor,'events':[event]}
        saved=await self.client.put(path,headers=self.auth(self.owner),json=payload)
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual(saved.json()['events'][0]['title'],'First message')
        self.assertEqual(saved.json()['events'][0]['evidence_ids'],[evidence_id])
        self.assertEqual(saved.json()['editor_state'],editor)
        for actor in [self.staff,self.lawyer]:
            viewed=await self.client.get(path,headers=self.auth(actor))
            self.assertNotIn('PRIVATE clarification draft',viewed.text)
            self.assertNotIn('Fictional private draft',viewed.text)
        payload.update(expected_version=1,status='survivor_confirmed')
        payload['events'][0]['evidence_ids']=[str(uuid4())]
        self.assertEqual((await self.client.put(path,headers=self.auth(self.owner),json=payload)).status_code,422)
        payload['events'][0]['evidence_ids']=[evidence_id]
        saved=await self.client.put(path,headers=self.auth(self.owner),json=payload)
        self.assertEqual(saved.status_code,200,saved.text)
        shared=(await self.client.get(path,headers=self.auth(self.lawyer))).json()
        self.assertEqual(shared['events'][0]['location'],'Example platform')
        self.assertEqual(shared['editor_state'],{})

    async def test_deferred_task_is_owner_only_persists_and_clears_on_confirmation(self):
        path=f'/cases/{self.case_id}/timeline'
        initial=(await self.client.get(path,headers=self.auth(self.owner))).json()
        payload=dict(expected_version=0,assessment_id=initial['assessment_id'],status='private_draft',events=[],editor_state={'deferred':True})
        saved=await self.client.put(path,headers=self.auth(self.owner),json=payload)
        self.assertEqual(saved.status_code,200,saved.text)
        tasks=await self.client.get('/cases/tasks/pending',headers=self.auth(self.owner))
        self.assertEqual(tasks.status_code,200,tasks.text)
        self.assertEqual(tasks.json()[0]['case_id'],str(self.case_id))
        for actor in (self.other,self.staff,self.lawyer):
            self.assertEqual((await self.client.get('/cases/tasks/pending',headers=self.auth(actor))).json(),[])
        payload.update(expected_version=1,editor_state={'responses':{}},events=[dict(id='one',text='A remembered event',reported_time='yesterday')])
        await self.client.put(path,headers=self.auth(self.owner),json=payload)
        self.assertEqual(len((await self.client.get('/cases/tasks/pending',headers=self.auth(self.owner))).json()),1)
        payload.update(expected_version=2,status='survivor_confirmed')
        saved=await self.client.put(path,headers=self.auth(self.owner),json=payload)
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual((await self.client.get('/cases/tasks/pending',headers=self.auth(self.owner))).json(),[])

    async def test_reference_timestamp_is_server_owned_and_preserved(self):
        path=f'/cases/{self.case_id}/timeline'
        initial=(await self.client.get(path,headers=self.auth(self.owner))).json()
        event=dict(id='one',text='A remembered event',reported_time='yesterday',time_anchor='1900-01-01',recorded_at='1900-01-01T00:00:00Z',time_zone='Africa/Lagos')
        payload=dict(expected_version=0,assessment_id=initial['assessment_id'],status='survivor_confirmed',events=[event])
        saved=await self.client.put(path,headers=self.auth(self.owner),json=payload)
        self.assertEqual(saved.status_code,200,saved.text)
        first=saved.json()['events'][0]
        self.assertNotEqual(first['time_anchor'],'1900-01-01')
        payload.update(expected_version=1)
        saved=await self.client.put(path,headers=self.auth(self.owner),json=payload)
        self.assertEqual(saved.json()['events'][0]['recorded_at'],first['recorded_at'])
        self.assertEqual(saved.json()['events'][0]['date_start'],first['date_start'])
        viewed=await self.client.get(path,headers=self.auth(self.lawyer))
        self.assertEqual(viewed.json()['events'][0]['recorded_at'],first['recorded_at'])

    async def test_late_confirmation_keeps_original_story_recording_reference(self):
        from datetime import datetime,timezone
        from cases.models.cases import Testimony
        text='Yesterday a fictional message arrived.'
        async with self.sessions() as db:
            db.add(Testimony(case_id=self.case_id,user_id=self.owner.id,text=text,date_added=datetime(2025,1,10,23,30,tzinfo=timezone.utc)))
            await db.commit()
        path=f'/cases/{self.case_id}/timeline'
        initial=(await self.client.get(path,headers=self.auth(self.owner))).json()
        payload=dict(expected_version=0,assessment_id=initial['assessment_id'],status='survivor_confirmed',events=[dict(id='old',text=text,source_excerpt=text,source='ai_suggestion',reported_time='Yesterday',time_zone='Africa/Lagos')])
        saved=await self.client.put(path,headers=self.auth(self.owner),json=payload)
        self.assertEqual(saved.status_code,200,saved.text)
        event=saved.json()['events'][0]
        self.assertEqual(event['time_anchor'],'2025-01-11')
        self.assertEqual(event['date_start'],'2025-01-10')
        self.assertTrue(event['recorded_at'].startswith('2025-01-10T23:30'))
