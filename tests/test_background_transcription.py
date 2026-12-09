import io
import wave
from datetime import timedelta
from uuid import UUID, uuid4
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from sqlalchemy import select
from tests.test_report_wizard import ReportWizardTests
from cases.models.transcription import TranscriptionJob, RecordingSession
from cases.transcription_worker import run_once, finish, now, ProviderFailure
from includes.utils.security import create_access_token

class BackgroundTranscriptionTests(IsolatedAsyncioTestCase):
    asyncSetUp = ReportWizardTests.asyncSetUp
    asyncTearDown = ReportWizardTests.asyncTearDown
    consent = ReportWizardTests.consent
    allow_transcription = ReportWizardTests.allow_transcription

    async def upload(self, recording_id, index=0):
        stream=io.BytesIO()
        with wave.open(stream,'wb') as out:
            out.setnchannels(1);out.setsampwidth(2);out.setframerate(16000);out.writeframes(b'\0\0'*1600)
        with patch('cases.transcription.get_storage_service', return_value=self.storage), patch('cases.transcription.provider', new_callable=AsyncMock) as remote:
            response=await self.client.post(f'/transcriptions?recording_id={recording_id}&chunk_index={index}&case_id={self.case_id}',content=stream.getvalue())
            self.assertEqual(response.status_code,201,response.text)
            remote.assert_not_called()
        return UUID(response.json()['id'])

    async def setup_recording(self, count=2, story='Typed words already saved.'):
        await self.consent(); await self.allow_transcription(self.case_id)
        self.recording=uuid4();self.ids=[];self.case=UUID(self.case_id)
        for index in range(count):self.ids.append(await self.upload(self.recording,index))
        draft={**self.payload,'testimony':story,'expected_story_version':0} if story else None
        self.complete={'section_count':count,'case_id':str(self.case),'draft':draft}
        with patch('cases.recordings.wake_transcription',new_callable=AsyncMock):
            response=await self.client.post(f'/transcriptions/recordings/{self.recording}/complete',json=self.complete)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['status'],'queued')

    async def due(self):
        async with self.sessions() as db:
            for job in (await db.scalars(select(TranscriptionJob))).all():job.available_after=now()-timedelta(seconds=1)
            await db.commit()

    async def complete_without_browser(self):
        async def remote(path,payload=None):
            if path=='/transcribe/StartTranscriptionJob':return {'job_id':payload['upload_id'],'status':'QUEUED'}
            if path.endswith('/result'):return {'results':{'transcripts':[{'transcript':'Fictional later event.' if self.ids[1].hex in path else 'Fictional first event.'}],'items':[]}}
            return {'status':'COMPLETED'}
        async def upload(job):return 'provider-'+job.id.hex
        with patch('cases.transcription_worker.upload_to_provider',side_effect=upload),patch('cases.transcription_worker.provider',side_effect=remote):
            for _ in range(15):
                await self.due()
                if not await run_once(self.sessions):break
        return await self.client.get(f'/transcriptions/recordings/{self.recording}')

    async def test_background_completes_after_client_leaves_and_review_is_private_idempotent(self):
        await self.setup_recording()
        # No status requests or browser-side polling occur while the worker runs.
        result=await self.complete_without_browser()
        self.assertEqual(result.json()['status'],'ready',result.text)
        self.assertEqual(result.json()['transcript'],'Fictional first event.\n\nFictional later event.')
        notices=await self.client.get('/workspace/notifications?dashboard=survivor')
        self.assertIn('Your transcript is ready',notices.text)
        payload={'expected_version':1,'text':'My corrected transcript.'}
        accepted=await self.client.post(f'/transcriptions/recordings/{self.recording}/apply',json=payload)
        self.assertEqual(accepted.status_code,200,accepted.text)
        self.assertEqual(accepted.json()['story']['pending_text'],'Typed words already saved.\n\nMy corrected transcript.')
        again=await self.client.post(f'/transcriptions/recordings/{self.recording}/apply',json=payload)
        self.assertEqual(again.json()['story']['version'],2)
        reopened=await self.client.get(f'/cases/{self.case}/story')
        self.assertFalse(reopened.json()['confirmed'])
        self.assertNotIn('Your transcript is ready',(await self.client.get('/workspace/notifications?dashboard=survivor')).text)

    async def test_audio_only_draft_and_upload_manifest_are_recoverable(self):
        await self.consent(); await self.allow_transcription(self.case_id);self.recording=uuid4();await self.upload(self.recording)
        self.assertFalse(await run_once(self.sessions))
        payload={'case_id':self.case_id,'section_count':2}
        incomplete=await self.client.post(f'/transcriptions/recordings/{self.recording}/complete',json=payload)
        self.assertEqual(incomplete.status_code,409)
        payload['section_count']=1
        with patch('cases.recordings.wake_transcription',new_callable=AsyncMock):
            saved=await self.client.post(f'/transcriptions/recordings/{self.recording}/complete',json=payload)
            repeated=await self.client.post(f'/transcriptions/recordings/{self.recording}/complete',json=payload)
        self.assertEqual(saved.json()['case_id'],repeated.json()['case_id'])
        self.assertEqual(len((await self.client.get('/cases')).json()),1)
        self.assertEqual((await self.client.get('/transcriptions/recordings')).json()['items'][0]['status'],'queued')
        submitted = await self.client.post(f"/cases/{payload['case_id']}/submit")
        self.assertEqual(submitted.status_code, 409, submitted.text)
        self.assertIn('review and confirm your transcript', submitted.text)

    async def test_lease_recovery_and_completed_result_reconciliation(self):
        await self.setup_recording()
        async with self.sessions() as db:
            for index,id in enumerate(self.ids):
                job=await db.get(TranscriptionJob,id);job.status='COMPLETED';job.result={'text':str(index),'words':[]}
            await db.commit()
        await finish(self.sessions,self.recording)
        self.assertEqual((await self.client.get(f'/transcriptions/recordings/{self.recording}')).json()['transcript'],'0\n\n1')

    async def test_other_user_cannot_list_or_complete_retry_apply_results(self):
        await self.setup_recording()
        other={'Authorization':'Bearer '+create_access_token(subject=str(self.stranger_id))}
        self.assertEqual((await self.client.get('/transcriptions/recordings',headers=other)).json()['items'],[])
        for action,payload in [('complete',self.complete),('retry',{}),('apply',{'expected_version':0,'text':'attack'})]:
            self.assertEqual((await self.client.post(f'/transcriptions/recordings/{self.recording}/{action}',json=payload,headers=other)).status_code,404)

    async def test_ambiguous_start_never_submits_twice_and_conflicting_story_is_preserved(self):
        await self.setup_recording()
        async with self.sessions() as db:
            job=await db.get(TranscriptionJob,self.ids[0]);job.status='starting';job.upload_id='known-upload';job.attempts=4
            await db.commit()
        with patch('cases.transcription_worker.provider',new=AsyncMock(side_effect=ProviderFailure(not_found=True))) as provider:
            await run_once(self.sessions)
            self.assertTrue(provider.call_args.args[0].endswith('/known-upload'))
            self.assertEqual(provider.call_args.args[0].count('StartTranscriptionJob'),0)
        row=(await self.client.get(f'/transcriptions/recordings/{self.recording}')).json()
        self.assertEqual(row['status'],'failed');self.assertFalse(row['can_retry'])

    async def test_conflict_does_not_replace_newer_story_or_consume_transcript(self):
        await self.setup_recording()
        await self.complete_without_browser()
        changed=await self.client.put(f'/cases/{self.case}/story',json={'expected_version':1,'text':'Newer words from another window.','kind':'correction','confirm':False})
        self.assertEqual(changed.status_code,200)
        rejected=await self.client.post(f'/transcriptions/recordings/{self.recording}/apply',json={'expected_version':1,'text':'Transcript correction.','base_text':'Old words.'})
        self.assertEqual(rejected.status_code,409)
        self.assertEqual((await self.client.get(f'/transcriptions/recordings/{self.recording}')).json()['status'],'ready')
        self.assertEqual((await self.client.get(f'/cases/{self.case}/story')).json()['pending_text'],'Newer words from another window.')

    async def test_reclaimed_lease_changes_token_and_does_not_double_claim(self):
        from cases.transcription_worker import claim
        await self.setup_recording(count=1)
        first=await claim(self.sessions)
        self.assertIsNone(await claim(self.sessions))
        async with self.sessions() as db:
            job=await db.get(TranscriptionJob,first[0]);job.lease_until=now()-timedelta(seconds=1);await db.commit()
        second=await claim(self.sessions)
        self.assertEqual(first[0],second[0]);self.assertNotEqual(first[1],second[1])

    async def test_late_review_preserves_capture_time_and_zone(self):
        from cases.models.story import StoryRevision
        from datetime import datetime, timezone
        await self.setup_recording()
        captured=datetime(2026,11,1,23,30,tzinfo=timezone.utc)
        async with self.sessions() as db:
            row=await db.get(RecordingSession,self.recording)
            row.date_added=captured;row.time_zone='Africa/Lagos';await db.commit()
        await self.complete_without_browser()
        result=await self.client.post(f'/transcriptions/recordings/{self.recording}/apply',json={'expected_version':1,'text':'Yesterday a fictional message arrived.'})
        self.assertEqual(result.status_code,200,result.text)
        async with self.sessions() as db:
            latest=await db.scalar(select(StoryRevision).where(StoryRevision.case_id==self.case).order_by(StoryRevision.version.desc()))
            self.assertEqual(latest.recorded_at.replace(tzinfo=timezone.utc),captured)
            self.assertEqual(latest.recorded_timezone,'Africa/Lagos')
