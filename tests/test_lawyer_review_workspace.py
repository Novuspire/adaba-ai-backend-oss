import unittest
from unittest.mock import patch,AsyncMock
from types import SimpleNamespace
from uuid import uuid4
from sqlalchemy import select
import test_preparation_documents as fixtures
from cases.models.cases import Case,CaseEvidence,Testimony
from cases.models.lawyer_workspace import EvidenceReview
from assets.models.assets import Asset

class ReviewWorkspaceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown=fixtures.PreparationDocumentTests.asyncTearDown
    auth=fixtures.PreparationDocumentTests.auth

    async def test_saved_transcription_audio_is_available_only_to_current_assigned_lawyer(self):
        from cases.models.transcription import TranscriptionJob
        async with self.sessions() as db:
            recording_id = uuid4()
            jobs = [TranscriptionJob(case_id=self.case_id, user_id=self.owner.id, consent_id=self.record.consent_id,
                recording_id=recording_id, chunk_index=i, sha256='test', storage_key=f'private/section-{i}.wav',
                bucket='private', upload_id='', status='COMPLETED') for i in [1, 0]]
            db.add_all(jobs)
            # Another case's private recording must not leak through the URL.
            hidden = TranscriptionJob(case_id=uuid4(), user_id=self.owner.id, consent_id=self.record.consent_id,
                recording_id=uuid4(), chunk_index=0, sha256='test', storage_key='hidden.wav', bucket='private', upload_id='', status='saved')
            db.add(hidden)
            await db.commit()
            job_id, hidden_id = jobs[0].id, hidden.id
        workspace = (await self.client.get(f'/legal/cases/{self.case_id}/testimony-workspace', headers=self.auth(self.lawyer))).json()
        self.assertEqual([row['index'] for row in workspace['recordings']], [0, 1])
        self.assertNotIn('storage_key', str(workspace))
        path = f'/legal/cases/{self.case_id}/recordings/{job_id}/audio'
        storage = SimpleNamespace(download=AsyncMock(return_value=SimpleNamespace(success=True, content=b'fictional-wav')))
        with patch('includes.services.get_storage_service', return_value=storage):
            response = await self.client.get(path, headers=self.auth(self.lawyer))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.content, b'fictional-wav')
            self.assertIn('no-store', response.headers['cache-control'])
            for actor in [self.owner, self.staff, self.other]:
                self.assertEqual((await self.client.get(path, headers=self.auth(actor))).status_code, 404)
            self.assertEqual((await self.client.get(f'/legal/cases/{self.case_id}/recordings/{hidden_id}/audio', headers=self.auth(self.lawyer))).status_code, 404)
            async with self.sessions() as db:
                case = await db.get(Case, self.case_id)
                case.lawyer_sharing_allowed = False
                await db.commit()
            self.assertEqual((await self.client.get(path, headers=self.auth(self.lawyer))).status_code, 404)
        self.assertEqual(storage.download.await_count, 1)

    async def test_evidence_verification_requires_assigned_lawyer_and_all_items_accepted(self):
        async with self.sessions() as db:
            item=CaseEvidence(case_id=self.case_id,variant='link',link='https://example.com/SAMPLE');db.add(item);await db.commit();eid=item.id
        path=f'/legal/cases/{self.case_id}/evidence-verification';payload={'evidence_ids':[str(eid)]}
        for actor in [self.owner,self.staff,self.other]:
            self.assertEqual((await self.client.post(path,headers=self.auth(actor),json=payload)).status_code,404)
        self.assertEqual((await self.client.post(path,headers=self.auth(self.lawyer),json=payload)).status_code,409)
        await self.client.post(f'/legal/cases/{self.case_id}/evidence/{eid}/review',headers=self.auth(self.lawyer),json={'request_id':str(uuid4()),'expected_status':'under_review','status':'accepted'})
        verified=await self.client.post(path,headers=self.auth(self.lawyer),json=payload)
        self.assertEqual(verified.status_code,200,verified.text)
        self.assertEqual(verified.json()['case_status'],'evidence_verified')
        stale=await self.client.post(path,headers=self.auth(self.lawyer),json={'evidence_ids':[str(uuid4())]})
        self.assertEqual(stale.status_code,409)
        reset=await self.client.post(f'/legal/cases/{self.case_id}/evidence/{eid}/review',headers=self.auth(self.lawyer),json={'request_id':str(uuid4()),'expected_status':'accepted','status':'needs_context','context_request':'SAMPLE more context'})
        self.assertEqual(reset.json()['case_status'],'lawyer_assigned')

    async def test_affidavit_placeholder_labels_are_readable_without_changing_report_prose(self):
        from cases.document_exports import readable_document_text
        raw='deponent_full_name: [TO BE CONFIRMED]\nbasis_of_knowledge_for_each_paragraph: [TO BE CONFIRMED]\nI saw a filename_with_underscores.'
        text=readable_document_text('affidavit',raw)
        self.assertIn('Full name of the person making this statement:',text)
        self.assertIn('How you know the facts in each paragraph:',text)
        self.assertIn('filename_with_underscores',text)

    async def test_notes_private_and_assignment_revocation(self):
        path=f'/legal/cases/{self.case_id}/testimony-workspace'
        response=await self.client.get(path,headers=self.auth(self.lawyer));self.assertEqual(response.status_code,200,response.text)
        saved=await self.client.put(path,headers=self.auth(self.lawyer),json={'expected_version':0,'private_notes':'PRIVATE TEST NOTE','reviewed':True})
        self.assertEqual(saved.status_code,200,saved.text);self.assertEqual(saved.json()['private_notes'],'PRIVATE TEST NOTE');self.assertIsNotNone(saved.json()['reviewed_at'])
        for actor in [self.owner,self.staff,self.other]:self.assertEqual((await self.client.get(path,headers=self.auth(actor))).status_code,404)
        conflict=await self.client.put(path,headers=self.auth(self.lawyer),json={'expected_version':0,'private_notes':'Stale','reviewed':False});self.assertEqual(conflict.status_code,409)
        for actor in [self.owner,self.staff]:
            public=await self.client.get(f'/cases/{self.case_id}/evidence-workspace',headers=self.auth(actor));self.assertNotIn('PRIVATE TEST NOTE',public.text)
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.assigned_lawyer_id=None;await db.commit()
        self.assertEqual((await self.client.get(path,headers=self.auth(self.lawyer))).status_code,404)

    async def test_context_request_persists_status_and_reaches_survivor_once(self):
        async with self.sessions() as db:
            item=CaseEvidence(case_id=self.case_id,variant='link',link='https://example.com/SAMPLE');db.add(item);await db.commit();eid=item.id
        path=f'/legal/cases/{self.case_id}/evidence/{eid}/review'
        payload={'request_id':str(uuid4()),'expected_status':'under_review','status':'needs_context','context_request':'SAMPLE: What does this placeholder show?'}
        for actor in [self.owner,self.staff,self.other]:self.assertEqual((await self.client.post(path,headers=self.auth(actor),json=payload)).status_code,404)
        for _ in range(2):
            result=await self.client.post(path,headers=self.auth(self.lawyer),json=payload);self.assertEqual(result.status_code,200,result.text)
        view=(await self.client.get(f'/cases/{self.case_id}/evidence-workspace',headers=self.auth(self.owner))).json()
        self.assertTrue((await self.client.get(f'/cases/{self.case_id}/survivor-workspace',headers=self.auth(self.owner))).json()['action_needed'])
        self.assertEqual(view['items'][0]['status'],'needs_context');self.assertIn('placeholder',view['items'][0]['context_request']['message'])
        thread=(await self.client.get(f'/cases/{self.case_id}/communication',headers=self.auth(self.owner))).json()
        self.assertEqual(len(thread['messages']),1);self.assertIn('Evidence clarification requested',thread['messages'][0]['text'])
        payload.update(request_id=str(uuid4()),expected_status='needs_context',status='accepted',context_request='')
        self.assertEqual((await self.client.post(path,headers=self.auth(self.lawyer),json=payload)).status_code,200)
        async with self.sessions() as db:self.assertEqual(len((await db.scalars(select(EvidenceReview))).all()),2)

    async def test_lawyer_download_rechecks_membership_and_assignment(self):
        async with self.sessions() as db:
            asset=Asset(original_filename='SAMPLE.png',mime_type='image/png',storage_key='sample',provider='memory');db.add(asset);await db.flush();db.add(CaseEvidence(case_id=self.case_id,media_id=asset.id));await db.commit();aid=asset.id
        service=SimpleNamespace(download=AsyncMock(return_value=SimpleNamespace(success=True,content=b'SAMPLE')))
        path=f'/review/cases/{self.case_id}/files/{aid}'
        with patch('cases.survivor_workspace.get_storage_service',return_value=service):
            self.assertEqual((await self.client.get(path,headers=self.auth(self.lawyer))).status_code,200)
            self.assertEqual((await self.client.get(path,headers=self.auth(self.other))).status_code,404)
            async with self.sessions() as db:
                case=await db.get(Case,self.case_id);case.lawyer_sharing_allowed=False;await db.commit()
            self.assertEqual((await self.client.get(path,headers=self.auth(self.lawyer))).status_code,404)
