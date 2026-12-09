import base64
import hashlib
import json
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch, MagicMock
import unittest
import httpx
from sqlalchemy import select
import test_preparation_documents as fixtures
from main import app
from library.models.uploads import LibraryUpload
from library.router import utcnow
from library.settings import LibrarySettings, get_library_settings, MAX_FILE
from library.storage import sign_upload
from library.worker import run_once, deliver

SETTINGS = LibrarySettings(bucket='fictional-legal-staging', CFA_PRIVATE_KNOWLEDGE_BASE_ID='private-test', CFA_SANDBOX_API_KEY='test-secret')

class LibraryUploadTests(unittest.IsolatedAsyncioTestCase):
    auth = fixtures.PreparationDocumentTests.auth
    async def asyncSetUp(self):
        await fixtures.PreparationDocumentTests.asyncSetUp(self)
        app.dependency_overrides[get_library_settings] = lambda: SETTINGS
        self.body = b'Fictional legal upload test'
        from uuid import uuid4
        self.payload = {'request_id': str(uuid4()), 'filename': 'fictional-law.txt', 'size_bytes': len(self.body),
                        'sha256': hashlib.sha256(self.body).hexdigest()}
        self.signer = patch('library.router.sign_upload', return_value={'url':'https://fictional.s3.eu-north-1.amazonaws.com/', 'fields':{'key':'fictional'}})
        self.signer.start()
    async def asyncTearDown(self):
        self.signer.stop()
        await fixtures.PreparationDocumentTests.asyncTearDown(self)
    async def start(self, user=None, **changes):
        return await self.client.post('/library/uploads', headers=self.auth(user or self.staff), json={**self.payload, **changes})
    async def test_roles_scope_size_and_idempotence(self):
        self.assertEqual((await self.start(self.owner)).status_code,403)
        self.assertEqual((await self.start(self.lawyer)).status_code,403)
        self.assertEqual((await self.start(self.other)).status_code,403)
        self.assertEqual((await self.start(size_bytes=MAX_FILE+1)).status_code,422)
        self.assertEqual((await self.start(filename='../law.pdf')).status_code,422)
        self.assertEqual((await self.start(library='shared')).status_code,422)
        self.assertEqual((await self.start()).status_code,201)
        self.assertEqual((await self.start()).status_code,201)
        self.assertEqual((await self.start(sha256='f'*64)).status_code,409)
        maximum=await self.start(request_id=__import__('uuid').uuid4().__str__(),size_bytes=MAX_FILE)
        self.assertEqual(maximum.status_code,201,maximum.text)
        id=self.payload['request_id']
        self.assertEqual((await self.client.get('/library/uploads/'+id,headers=self.auth(self.other))).status_code,403)
        self.assertEqual((await self.client.get('/library/uploads/'+id,headers=self.auth(self.owner))).status_code,403)
        recent=(await self.client.get('/library/uploads',headers=self.auth(self.staff))).json()
        self.assertEqual(len(recent),2)
        self.assertNotIn('test-secret',str(recent));self.assertNotIn('storage_key',str(recent))
    async def test_complete_verifies_before_queue_and_is_idempotent(self):
        await self.start()
        url='/library/uploads/'+self.payload['request_id']+'/complete'
        with patch('library.router.verify_upload',return_value=False):
            self.assertEqual((await self.client.post(url,headers=self.auth(self.staff))).status_code,422)
        with patch('library.router.verify_upload',return_value=True) as verify, patch('library.router.wake_worker',return_value=True):
            first=await self.client.post(url,headers=self.auth(self.staff))
            self.assertEqual(first.status_code,202,first.text)
            self.assertEqual(first.json()['status'],'queued')
            self.assertEqual((await self.client.post(url,headers=self.auth(self.staff))).json()['status'],'queued')
            verify.assert_called_once()
        async with self.sessions() as db:
            job=await db.get(LibraryUpload,__import__('uuid').UUID(self.payload['request_id']))
            job.status='processing';job.processing_at=utcnow()-timedelta(minutes=21);await db.commit()
        with patch('library.worker.deliver') as send:
            self.assertFalse(await run_once(self.sessions,SETTINGS));send.assert_not_called()
        status=(await self.client.get(url.removesuffix('/complete'),headers=self.auth(self.staff))).json()
        self.assertEqual(status['status'],'unconfirmed')
    async def test_worker_publishes_receipt_once_and_does_not_retry_uncertainty(self):
        await self.start()
        async with self.sessions() as db:
            job=await db.get(LibraryUpload,__import__('uuid').UUID(self.payload['request_id']))
            job.status='queued';await db.commit()
        with patch('library.worker.deliver',return_value=('unconfirmed','unconfirmed',None)) as send, patch('library.worker.remove_staged'):
            self.assertTrue(await run_once(self.sessions,SETTINGS))
            self.assertFalse(await run_once(self.sessions,SETTINGS));send.assert_called_once()

class LibraryDeliveryTests(unittest.TestCase):
    def job(self, body):
        from types import SimpleNamespace
        return SimpleNamespace(filename='fictional.txt',size_bytes=len(body),sha256=hashlib.sha256(body).hexdigest(),
            bucket='private',storage_key='library-staging/test',store_id='private-test',region='eu-north-1',expires_at=utcnow()+timedelta(minutes=10))
    def body(self,body):
        client=MagicMock();client.get_object.return_value={'ContentLength':len(body),'Body':MagicMock()}
        client.get_object.return_value['Body'].iter_chunks.return_value=[body]
        return client
    def provider(self,status=200, data=None):
        def factory(**kwargs):
            def handle(request):
                self.assertEqual(request.headers['authorization'],'Bearer test-secret')
                self.assertIn(b'private-test',request.read())
                return httpx.Response(status,json=data if data is not None else {'id':'receipt','file_id':'file','vector_store_id':'private-test'})
            return httpx.Client(transport=httpx.MockTransport(handle),**kwargs)
        return factory
    def test_stream_validates_content_and_verifies_provider_receipt(self):
        body=b'Fictional LAW test'
        with patch('library.worker.s3') as storage:
            storage.return_value.__enter__.return_value=self.body(body)
            self.assertEqual(deliver(self.job(body),SETTINGS,self.provider()),('accepted',None,'receipt','file'))
            self.assertEqual(deliver(self.job(body),SETTINGS,self.provider(413)),('failed','provider_limit',None))
            self.assertEqual(deliver(self.job(body),SETTINGS,self.provider(500)),('unconfirmed','unconfirmed',None))
            self.assertEqual(deliver(self.job(body),SETTINGS,self.provider(data={'id':'bad'})),('unconfirmed','unconfirmed',None))
            job=self.job(body);job.sha256='f'*64
            self.assertEqual(deliver(job,SETTINGS,self.provider())[1],'invalid_file')
            storage.return_value.__enter__.return_value=self.body(b'\xff\0bad')
            self.assertEqual(deliver(self.job(b'\xff\0bad'),SETTINGS,self.provider())[1],'invalid_file')
    def test_presigned_policy_binds_exact_size_key_checksum_and_encryption(self):
        body=b'fictional'
        with patch('library.storage.s3') as storage:
            client=storage.return_value.__enter__.return_value
            sign_upload(self.job(body))
            args=client.generate_presigned_post.call_args
            self.assertEqual(args.args,('private','library-staging/test'))
            self.assertIn(['content-length-range',len(body),len(body)],args.kwargs['Conditions'])
            fields=args.kwargs['Fields']
            self.assertEqual(fields['x-amz-checksum-sha256'],base64.b64encode(hashlib.sha256(body).digest()).decode())
            self.assertEqual(fields['x-amz-server-side-encryption'],'AES256')
