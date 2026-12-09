import unittest
from sqlalchemy import select
import test_preparation_documents as fixtures
from test_assessment_framework import inputs
from cases.models.cases import Case, CaseEvidence
from cases.models.framework import FrameworkReview
from uuid import uuid4

class FrameworkReviewTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown=fixtures.PreparationDocumentTests.asyncTearDown
    auth=fixtures.PreparationDocumentTests.auth
    async def test_roles_save_history_stale_idempotence(self):
        path=f'/review/cases/{self.case_id}/framework-assessment'
        for actor in (self.owner,self.other):
            self.assertEqual((await self.client.get(path,headers=self.auth(actor))).status_code,404)
        initial=(await self.client.get(path,headers=self.auth(self.staff))).json()
        payload=dict(**inputs(0),request_id=str(uuid4()),expected_version=0,expected_snapshot=initial['snapshot_digest'])
        payload['urgent_flags']['immediate_danger']=True
        saved=await self.client.post(path,headers=self.auth(self.staff),json=payload)
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual(saved.json()['review']['result']['risk']['level'],'High')
        self.assertEqual(saved.json()['review']['result']['evidence']['score'],0)
        repeated=await self.client.post(path,headers=self.auth(self.staff),json=payload)
        self.assertEqual(repeated.json()['version'],1)
        for actor in (self.owner,self.other):
            self.assertEqual((await self.client.post(path,headers=self.auth(actor),json=payload)).status_code,404)
        lawyer=(await self.client.get(path,headers=self.auth(self.lawyer))).json()
        self.assertEqual(lawyer['review']['result']['risk']['level'],'High')
        payload['request_id']=str(uuid4())
        self.assertEqual((await self.client.post(path,headers=self.auth(self.staff),json=payload)).status_code,409)
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id)
            self.assertEqual(case.priority,'High');self.assertFalse(case.action_needed);self.assertNotEqual(case.status,'court_ready')
            db.add(CaseEvidence(case_id=self.case_id,variant='link',link='https://example.com/fictional'))
            await db.commit()
        stale=(await self.client.get(path,headers=self.auth(self.staff))).json()
        self.assertTrue(stale['review']['stale'])
        payload.update(expected_version=1,expected_snapshot=stale['snapshot_digest'])
        saved=await self.client.post(path,headers=self.auth(self.lawyer),json=payload)
        self.assertEqual(saved.status_code,200,saved.text)
        async with self.sessions() as db:
            self.assertEqual(len((await db.scalars(select(FrameworkReview))).all()),2)
            case=await db.get(Case,self.case_id);case.lawyer_sharing_allowed=False;await db.commit()
        self.assertEqual((await self.client.get(path,headers=self.auth(self.lawyer))).status_code,404)
    async def test_no_evidence_quality_claim_and_closed_case(self):
        path=f'/review/cases/{self.case_id}/framework-assessment'
        initial=(await self.client.get(path,headers=self.auth(self.staff))).json()
        payload=dict(**inputs(3),request_id=str(uuid4()),expected_version=0,expected_snapshot=initial['snapshot_digest'])
        self.assertEqual((await self.client.post(path,headers=self.auth(self.staff),json=payload)).status_code,422)
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.status='closed';await db.commit()
        payload['evidence']['digital']['rating']=0
        self.assertEqual((await self.client.post(path,headers=self.auth(self.staff),json=payload)).status_code,409)
    async def test_legal_relevance_requires_jurisdiction(self):
        path=f'/review/cases/{self.case_id}/framework-assessment'
        initial=(await self.client.get(path,headers=self.auth(self.staff))).json()
        payload=dict(**inputs(0),request_id=str(uuid4()),expected_version=0,expected_snapshot=initial['snapshot_digest'])
        payload['evidence']['legal']['rating']=2
        rejected=await self.client.post(path,headers=self.auth(self.staff),json=payload)
        self.assertEqual(rejected.status_code,422,rejected.text)
