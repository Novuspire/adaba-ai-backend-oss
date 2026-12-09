import os
import unittest
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4
from datetime import datetime, timezone, timedelta
import httpx
from PIL import Image, PngImagePlugin
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from includes.utils.database import Base, auto_discover_models, get_db
from includes.utils.security import create_access_token
from includes.services.storage.memory import MemoryStorageService
from includes.services.storage.schemas import UploadResult
from feedback.models.tickets import FeedbackTicket, FeedbackScreenshot
from users.models.users import User
from main import app


class FeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        auto_discover_models()
        self.engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        async with self.engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.owner = User(email='reporter@example.test', role='survivor')
        self.lawyer = User(email='lawyer@example.test', role='lawyer')
        self.staff = User(email='staff@example.test', role='organisation')
        self.other = User(email='other@example.test', role='survivor')
        self.outside = User(email='outside@example.test', role='organisation', organization_key='elsewhere')
        async with self.sessions() as db:
            db.add_all([self.owner,self.lawyer,self.staff,self.other,self.outside]); await db.commit()
        async def isolated():
            async with self.sessions() as db: yield db
        app.dependency_overrides[get_db] = isolated
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')
        self.storage = MemoryStorageService()
        self.patch = patch('feedback.router.get_storage_service', return_value=self.storage); self.patch.start()
        self.env = patch.dict(os.environ, {'ADABA_DEVELOPER_ACCESS_ENABLED':'false'}); self.env.start()

    async def asyncTearDown(self):
        self.patch.stop(); self.env.stop(); await self.client.aclose(); app.dependency_overrides.clear(); await self.engine.dispose()

    def auth(self, user): return {'Authorization':'Bearer '+create_access_token(subject=str(user.id))}
    def payload(self, **kwargs):
        return {'request_id':str(uuid4()), 'title':'Cannot open evidence', 'description':'I clicked an evidence file and the page did not open.',
                'category':'bug','dashboard':'survivor','page_path':'/survivor/cases?token=do-not-store#secret', **kwargs}
    async def submit(self, user=None, payload=None, files=None):
        import json
        return await self.client.post('/feedback', headers=self.auth(user or self.owner),
            data={'metadata':json.dumps(payload or self.payload())}, files=files or [])
    def png(self):
        out=BytesIO(); info=PngImagePlugin.PngInfo(); info.add_text('private','remove this metadata')
        Image.new('RGB',(40,30),'white').save(out,'PNG',pnginfo=info); return out.getvalue()

    async def test_survivor_feedback_uses_alias_for_reporter_and_replies(self):
        async with self.sessions() as db:
            owner = await db.get(User, self.owner.id)
            owner.first_name, owner.last_name, owner.survivor_alias = 'Private', 'Identity', 'River'
            owner.email = 'fictional-reporter@example.com'
            await db.commit()
        created = await self.submit()
        self.assertEqual(created.status_code, 201, created.text)
        path = '/feedback/' + created.json()['id']
        await self.client.post(path + '/replies', headers=self.auth(self.owner), json={'body': 'Fictional follow-up information'})
        await self.client.patch('/users/me', headers=self.auth(self.owner), json={'survivor_alias': 'Bluebird'})
        detail = await self.client.get(path, headers=self.auth(self.staff))
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()['reporter_label'], 'Bluebird')
        self.assertEqual(detail.json()['entries'][0]['author_label'], 'Bluebird')
        self.assertNotIn('Private Identity', detail.text)
        self.assertNotIn('fictional-reporter@example.com', detail.text)

    async def test_real_ticket_screenshot_and_access_boundaries(self):
        result=await self.submit(files=[('screenshots',('screen.png',self.png(),'image/png'))])
        self.assertEqual(result.status_code,201,result.text); ticket=result.json(); tid=ticket['id']; image=ticket['screenshots'][0]['id']
        self.assertEqual(ticket['page_path'],'/survivor/cases'); self.assertEqual(ticket['status'],'new')
        for user in [self.owner,self.staff]:
            self.assertEqual((await self.client.get('/feedback/'+tid,headers=self.auth(user))).status_code,200)
            file=await self.client.get(f'/feedback/{tid}/screenshots/{image}',headers=self.auth(user))
            self.assertEqual(file.status_code,200); self.assertEqual(file.headers['cache-control'],'private, no-store')
            with Image.open(BytesIO(file.content)) as im: self.assertNotIn('private',im.info)
        for user in [self.other,self.lawyer,self.outside]:
            for path in ['/feedback/'+tid,f'/feedback/{tid}/screenshots/{image}']:
                self.assertEqual((await self.client.get(path,headers=self.auth(user))).status_code,404)
        self.assertEqual((await self.client.get('/feedback')).status_code,401)
        self.assertEqual((await self.client.get('/feedback?scope=inbox',headers=self.auth(self.owner))).status_code,403)
        self.assertEqual((await self.client.get('/feedback?scope=inbox',headers=self.auth(self.outside))).json()['total'],0)
        self.assertEqual((await self.client.get('/feedback?scope=inbox',headers=self.auth(self.staff))).json()['total'],1)
        self.assertEqual((await self.client.get('/feedback',headers=self.auth(self.other))).json()['items'],[])

    async def test_replies_notes_assignment_and_status_are_persisted_and_scoped(self):
        ticket=(await self.submit()).json(); path='/feedback/'+ticket['id']
        for user in [self.owner,self.lawyer]:
            self.assertIn((await self.client.patch(path,headers=self.auth(user),json={'status':'closed'})).status_code,[403,404])
        self.assertEqual((await self.client.post(path+'/replies',headers=self.auth(self.owner),json={'body':'A private note','internal':True})).status_code,403)
        note=await self.client.post(path+'/replies',headers=self.auth(self.staff),json={'body':'Internal debugging context','internal':True})
        self.assertEqual(note.status_code,201,note.text)
        reply=await self.client.post(path+'/replies',headers=self.auth(self.staff),json={'body':'Can you retry the upload?'})
        self.assertEqual(reply.status_code,201)
        self.assertEqual((await self.client.post(path+'/replies',headers=self.auth(self.owner),json={'body':'I retried; it works.'})).status_code,201)
        result=await self.client.patch(path,headers=self.auth(self.staff),json={'status':'awaiting_clarification','assignee_id':str(self.staff.id)})
        self.assertEqual(result.status_code,200,result.text); self.assertEqual(result.json()['assignee_id'],str(self.staff.id))
        for assignee in [self.outside,self.lawyer]:
            self.assertEqual((await self.client.patch(path,headers=self.auth(self.staff),json={'assignee_id':str(assignee.id)})).status_code,422)
        own=(await self.client.get(path,headers=self.auth(self.owner))).json()
        self.assertFalse(any(x['internal'] for x in own['entries'])); self.assertNotIn('Internal debugging context',str(own))
        self.assertEqual(own['status'],'awaiting_clarification')
        self.assertEqual((await self.client.get('/feedback?scope=inbox&status=new',headers=self.auth(self.staff))).json()['total'],0)
        await self.client.patch(path,headers=self.auth(self.staff),json={'status':'closed'})
        self.assertEqual((await self.client.post(path+'/replies',headers=self.auth(self.owner),json={'body':'More information'})).status_code,409)
        await self.client.patch(path,headers=self.auth(self.staff),json={'status':'in_progress'})
        self.assertEqual((await self.client.post(path+'/replies',headers=self.auth(self.owner),json={'body':'More information'})).status_code,201)

    async def test_all_dashboard_roles_and_developer_exception(self):
        for user, dashboard in [(self.owner,'survivor'),(self.lawyer,'lawyer'),(self.staff,'organisation')]:
            result=await self.submit(user=user,payload=self.payload(dashboard=dashboard))
            self.assertEqual(result.status_code,201,result.text)
        self.assertEqual((await self.submit(payload=self.payload(dashboard='organisation'))).status_code,403)
        with patch.dict(os.environ,{'ADABA_DEVELOPER_ACCESS_ENABLED':'true','ADABA_DEVELOPER_USER_ID':str(self.owner.id),
            'ADABA_DEVELOPER_ACCESS_EXPIRES_AT':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}):
            self.assertTrue((await self.client.get('/feedback/capabilities',headers=self.auth(self.owner))).json()['can_manage'])
            self.assertEqual((await self.submit(payload=self.payload(dashboard='organisation'))).status_code,201)
        self.assertFalse((await self.client.get('/feedback/capabilities',headers=self.auth(self.owner))).json()['can_manage'])

    async def test_upload_validation_retry_and_cleanup(self):
        payload=self.payload(); files=[('screenshots',('s.png',self.png(),'image/png'))]
        first=await self.submit(payload=payload,files=files); second=await self.submit(payload=payload,files=files)
        self.assertEqual(first.json()['id'],second.json()['id'])
        self.assertEqual((await self.submit(payload={**payload,'title':'Changed title'},files=files)).status_code,409)
        self.assertEqual((await self.submit(files=[('screenshots',('bad.png',b'<script>bad</script>','image/png'))])).status_code,422)
        self.assertEqual((await self.submit(files=[('screenshots',('huge.png',b'x'*(2*1024*1024+1),'image/png'))])).status_code,413)
        self.assertEqual((await self.submit(files=files*4)).status_code,422)
        self.assertEqual((await self.submit(payload=self.payload(description='  '))).status_code,422)
        # A storage outage must roll back the ticket and clean successful prior uploads.
        original=self.storage.upload; calls=0
        async def fail_second(*args,**kwargs):
            nonlocal calls
            calls+=1
            if calls==2: return UploadResult(success=False,storage_key=kwargs['key'],bucket='test',provider='memory',error='outage')
            return await original(*args,**kwargs)
        count=len(self.storage._store)
        with patch.object(self.storage,'upload',side_effect=fail_second):
            result=await self.submit(files=files*2)
            self.assertEqual(result.status_code,503,result.text)
        self.assertEqual(len(self.storage._store),count)
        async with self.sessions() as db:
            self.assertEqual(len((await db.scalars(select(FeedbackTicket))).all()),1)
            self.assertEqual(len((await db.scalars(select(FeedbackScreenshot))).all()),1)

    async def test_reply_retry_does_not_duplicate_and_stream_body_limit_applies(self):
        ticket=(await self.submit()).json(); path='/feedback/'+ticket['id']+'/replies'
        payload={'body':'A fictional retry-safe reply','request_id':str(uuid4())}
        first=await self.client.post(path,headers=self.auth(self.owner),json=payload)
        second=await self.client.post(path,headers=self.auth(self.owner),json=payload)
        self.assertEqual(first.status_code,201,first.text)
        self.assertEqual(len(second.json()['entries']),1)
        async def oversized():
            yield b'--test-boundary\r\nContent-Disposition: form-data; name="screenshots"; filename="large.png"\r\nContent-Type: image/png\r\n\r\n'
            for _ in range(6): yield b'x'*(1024*1024)
            yield b'\r\n--test-boundary--\r\n'
        response=await self.client.post('/feedback',headers={**self.auth(self.owner),'Content-Type':'multipart/form-data; boundary=test-boundary'},content=oversized())
        self.assertEqual(response.status_code,413,response.text)

    async def test_account_deletion_removes_owned_feedback_without_blocking_the_account_flow(self):
        from users.models.auth import OneTimePassword, OTPPurpose
        ticket=(await self.submit(files=[('screenshots',('s.png',self.png(),'image/png'))])).json()
        async with self.sessions() as db:
            db.add(OneTimePassword(target=f'account_deletion:{self.owner.id}:{self.owner.email}',
                purpose=OTPPurpose.ACCOUNT_DELETION,code='123456',expires_at=datetime.now(timezone.utc)+timedelta(minutes=10)))
            await db.commit()
        with patch('feedback.cleanup.get_storage_service',return_value=self.storage):
            result=await self.client.post('/users/me/delete/confirm',headers=self.auth(self.owner),json={'otp':'123456'})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(len(self.storage._store),0)
        self.assertEqual((await self.client.get('/feedback/'+ticket['id'],headers=self.auth(self.staff))).status_code,404)

    async def test_reporter_moving_organizations_keeps_own_public_history_but_cannot_manage_old_ticket(self):
        ticket=(await self.submit()).json();path='/feedback/'+ticket['id']
        await self.client.post(path+'/replies',headers=self.auth(self.staff),json={'body':'Private old-organization note','internal':True})
        async with self.sessions() as db:
            reporter=await db.get(User,self.owner.id);reporter.role='organisation';reporter.organization_key='elsewhere';await db.commit()
        result=await self.client.get(path,headers=self.auth(self.owner))
        self.assertEqual(result.status_code,200)
        self.assertFalse(result.json()['can_manage'])
        self.assertNotIn('Private old-organization note',str(result.json()))
        self.assertEqual((await self.client.patch(path,headers=self.auth(self.owner),json={'status':'closed'})).status_code,403)
        self.assertEqual((await self.client.post(path+'/replies',headers=self.auth(self.owner),json={'body':'Internal','internal':True})).status_code,403)
        self.assertEqual((await self.client.get('/feedback/assignees?ticket_id='+ticket['id'],headers=self.auth(self.owner))).status_code,403)
