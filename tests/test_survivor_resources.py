import json
from io import BytesIO
from unittest.mock import patch,AsyncMock
import unittest
from types import SimpleNamespace
from PIL import Image
from sqlalchemy import select
import test_preparation_documents as fixtures
from resources.models.resource import SurvivorResource

class ResourceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown=fixtures.PreparationDocumentTests.asyncTearDown
    auth=fixtures.PreparationDocumentTests.auth
    async def create(self,actor=None,**updates):
        data=dict(title='A helpful guide',description='A short survivor resource.',kind='article',content='Your choices matter.',status='draft');data.update(updates)
        return await self.client.post('/resources',headers=self.auth(actor or self.staff),data={'metadata':json.dumps(data)})
    async def test_publish_scope_and_roles(self):
        for actor in (self.owner,self.lawyer): self.assertEqual((await self.create(actor)).status_code,403)
        created=await self.create();self.assertEqual(created.status_code,201,created.text)
        item=created.json();path='/resources/'+item['id']
        self.assertEqual((await self.client.get('/resources',headers=self.auth(self.owner))).json(),[])
        self.assertEqual((await self.client.get(path,headers=self.auth(self.owner))).status_code,404)
        self.assertEqual((await self.client.get('/resources?manage=true',headers=self.auth(self.owner))).status_code,403)
        metadata=dict(title=item['title'],description=item['description'],content=item['content'],kind='article',status='published',expected_version=1)
        response=await self.client.put(path,headers=self.auth(self.staff),data={'metadata':json.dumps(metadata)})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(len((await self.client.get('/resources',headers=self.auth(self.owner))).json()),1)
        self.assertEqual((await self.client.get(path,headers=self.auth(self.other))).status_code,404)
        self.assertEqual((await self.client.put(path,headers=self.auth(self.staff),data={'metadata':json.dumps(metadata)})).status_code,409)
        metadata.update(expected_version=2,status='draft')
        await self.client.put(path,headers=self.auth(self.staff),data={'metadata':json.dumps(metadata)})
        self.assertEqual((await self.client.get(path,headers=self.auth(self.owner))).status_code,404)
    async def test_files_are_stored_and_served_only_when_published(self):
        image=BytesIO();Image.new('RGB',(20,20),'blue').save(image,format='PNG')
        storage=SimpleNamespace(upload=AsyncMock(return_value=SimpleNamespace(success=True,storage_key='safe-key',bucket='test')),download=AsyncMock(return_value=SimpleNamespace(success=True,content=b'%PDF-test')),delete=AsyncMock())
        data=dict(title='Download guide',description='Fictional test guide.',kind='document',status='published')
        with patch('resources.router.get_storage_service',return_value=storage):
            created=await self.client.post('/resources',headers=self.auth(self.staff),data={'metadata':json.dumps(data)},files={'cover':('cover.png',image.getvalue(),'image/png'),'document':('guide.pdf',b'%PDF-test','application/pdf')})
            self.assertEqual(created.status_code,201,created.text)
            path='/resources/'+created.json()['id']+'/files/document'
            response=await self.client.get(path,headers=self.auth(self.owner));self.assertEqual(response.status_code,200)
            self.assertIn('attachment',response.headers['content-disposition'])
            self.assertEqual((await self.client.get(path,headers=self.auth(self.other))).status_code,404)
    async def test_rejects_unsafe_links_and_missing_documents(self):
        for url in ('javascript:alert(1)','https://user:secret@example.com','//example.com'):
            result=await self.create(kind='link',url=url)
            self.assertEqual(result.status_code,422,result.text)
        result=await self.create(kind='document',status='published');self.assertEqual(result.status_code,422)

    async def test_invalid_upload_and_storage_failure_do_not_publish(self):
        data=dict(title='Test resource',description='Fictional resource',kind='document',status='published')
        result=await self.client.post('/resources',headers=self.auth(self.staff),data={'metadata':json.dumps(data)},files={'document':('invalid.pdf',b'not a pdf','application/pdf')})
        self.assertEqual(result.status_code,422)
        storage=SimpleNamespace(upload=AsyncMock(return_value=SimpleNamespace(success=False)),delete=AsyncMock())
        with patch('resources.router.get_storage_service',return_value=storage):
            result=await self.client.post('/resources',headers=self.auth(self.staff),data={'metadata':json.dumps(data)},files={'document':('guide.pdf',b'%PDF-test','application/pdf')})
        self.assertEqual(result.status_code,503)
        self.assertEqual((await self.client.get('/resources',headers=self.auth(self.owner))).json(),[])

    async def test_upload_body_bound_before_multipart_parsing(self):
        result=await self.client.post('/resources',headers={**self.auth(self.staff),'content-type':'multipart/form-data; boundary=test'},content=b'x'*3000001)
        self.assertEqual(result.status_code,413)
