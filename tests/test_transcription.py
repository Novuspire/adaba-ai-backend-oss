import io
import wave
from uuid import UUID, uuid4
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from tests.test_report_wizard import ReportWizardTests
from cases.models.transcription import TranscriptionJob
from includes.utils.security import create_access_token

class TranscriptionTests(IsolatedAsyncioTestCase):
    asyncSetUp = ReportWizardTests.asyncSetUp
    asyncTearDown = ReportWizardTests.asyncTearDown
    consent = ReportWizardTests.consent
    allow_transcription = ReportWizardTests.allow_transcription

    async def test_recording_requires_current_consent_and_preserves_private_sections(self):
        audio=io.BytesIO()
        with wave.open(audio,'wb') as out:
            out.setnchannels(1);out.setsampwidth(2);out.setframerate(16000);out.writeframes(b'\0\0'*1600)
        recording_id=uuid4()
        path=f'/transcriptions?recording_id={recording_id}&chunk_index=0&case_id={self.case_id}'
        self.assertEqual((await self.client.post(path,content=audio.getvalue())).status_code,409)
        await self.consent(); await self.allow_transcription(self.case_id)
        result={'upload_id':'sample-upload','upload_url':'https://sample.s3.amazonaws.com/upload','headers':{}}
        transport=AsyncMock()
        from httpx import Response, Request
        transport.put.return_value=Response(200,request=Request('PUT',result['upload_url']))
        manager=AsyncMock();manager.__aenter__.return_value=transport
        with patch('cases.transcription.provider',new=AsyncMock(return_value=result)), patch('cases.transcription.httpx.AsyncClient',return_value=manager), patch('cases.transcription.get_storage_service',return_value=self.storage):
            response=await self.client.post(path,content=audio.getvalue())
            self.assertEqual(response.status_code,201,response.text)
            id=response.json()['id']
            repeat=await self.client.post(path,content=audio.getvalue())
            self.assertEqual(repeat.json()['id'],id)
            audio_response=await self.client.get(f'/transcriptions/{id}/audio')
            self.assertEqual(audio_response.content,audio.getvalue())
        other={'Authorization':'Bearer '+create_access_token(subject=str(self.stranger_id))}
        for suffix in ['', '/result','/audio']:
            self.assertEqual((await self.client.get(f'/transcriptions/{id}'+suffix,headers=other)).status_code,404)
        self.assertEqual((await self.client.get(f'/transcriptions/recordings/{recording_id}',headers=other)).status_code,404)
        async with self.sessions() as db:
            job=await db.get(TranscriptionJob,UUID(id))
            self.assertIn('testimony-recordings/',job.storage_key)

    async def test_rejects_invalid_audio_before_contacting_cfa(self):
        await self.consent(); await self.allow_transcription(self.case_id)
        with patch('cases.transcription.provider',new_callable=AsyncMock) as provider:
            response=await self.client.post(f'/transcriptions?recording_id={uuid4()}&chunk_index=0&case_id={self.case_id}',content=b'not audio')
            self.assertEqual(response.status_code,422)
            provider.assert_not_called()
