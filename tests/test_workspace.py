import os
import unittest
from unittest.mock import patch
from uuid import uuid4
from datetime import datetime, timezone
import httpx
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from includes.utils.database import Base, auto_discover_models, get_db
from includes.utils.security import create_access_token
from users.models.users import User
from cases.models.cases import Case, Testimony, CaseEvidence, CaseDocument
from messaging.models.conversation import Conversation, ConversationParticipant
from messaging.models.message import Message
from feedback.models.tickets import FeedbackTicket, FeedbackEntry
from main import app


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        auto_discover_models()
        self.engine=create_async_engine('sqlite+aiosqlite:///:memory:')
        async with self.engine.begin() as c: await c.run_sync(Base.metadata.create_all)
        self.sessions=async_sessionmaker(self.engine,expire_on_commit=False)
        self.survivor=User(email='survivor@example.com',role='survivor')
        self.staff=User(email='staff@example.com',role='organisation')
        self.lawyer=User(email='lawyer@example.com',role='lawyer')
        self.stranger=User(email='stranger@example.com',role='lawyer')
        self.other=User(email='other@example.com',role='organisation',organization_key='outside')
        async with self.sessions() as db:
            db.add_all([self.survivor,self.staff,self.lawyer,self.stranger,self.other]);await db.flush()
            self.case=Case(user_id=self.survivor.id,case_no='A-TEST-1',status='lawyer_assigned',lawyer_sharing_allowed=True,assigned_lawyer_id=self.lawyer.id,assignment_revision='one')
            self.draft=Case(user_id=self.survivor.id,case_no='A-PRIVATE',status='draft')
            self.outside=Case(case_no='A-OUTSIDE',status='submitted',organization_key='outside')
            db.add_all([self.case,self.draft,self.outside]);await db.flush()
            db.add_all([Testimony(case_id=self.case.id,user_id=self.survivor.id,text='They threatened my workplace.'),
                CaseEvidence(case_id=self.case.id,context='Recorded threatening voicemail'),CaseDocument(case_id=self.case.id,title='Filed motion')])
            await db.commit()
        async def isolated():
            async with self.sessions() as db: yield db
        app.dependency_overrides[get_db]=isolated
        self.env=patch.dict(os.environ,{'ADABA_DEVELOPER_ACCESS_ENABLED':'false'});self.env.start()
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test')

    async def asyncTearDown(self):
        self.env.stop();app.dependency_overrides.clear();await self.client.aclose();await self.engine.dispose()

    def auth(self,u): return {'Authorization':'Bearer '+create_access_token(subject=str(u.id))}
    async def get(self,path,user): return await self.client.get('/workspace/'+path,headers=self.auth(user))

    async def test_search_text_sources_and_scopes(self):
        for q in ['A-TEST','workplace','voicemail','motion']:
            for u,d in [(self.survivor,'survivor'),(self.staff,'organisation'),(self.lawyer,'lawyer')]:
                r=await self.get(f'search?dashboard={d}&q={q}',u)
                self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['items'][0]['id'],str(self.case.id))
        self.assertEqual((await self.get('search?dashboard=lawyer&q=A-TEST',self.stranger)).json()['total'],0)
        self.assertEqual((await self.get('search?dashboard=organisation&q=A-TEST',self.other)).json()['total'],0)
        self.assertEqual((await self.get('search?dashboard=organisation&q=A-PRIVATE',self.staff)).json()['total'],0)
        self.assertEqual((await self.get('search?dashboard=survivor&q=A-PRIVATE',self.survivor)).json()['total'],1)
        self.assertEqual((await self.get('search?dashboard=organisation&q=staff',self.survivor)).status_code,403)
        self.assertEqual((await self.get('search?dashboard=lawyer&q=%25%25',self.lawyer)).json()['total'],0)
        self.assertEqual((await self.client.get('/workspace/search?dashboard=survivor&q=test')).status_code,401)

    async def test_search_directory_pagination_and_assignment_revocation(self):
        r=await self.get('search?dashboard=organisation&q=example&limit=1',self.staff)
        self.assertEqual(r.json()['total'],3);self.assertEqual(len(r.json()['items']),1)
        r2=await self.get('search?dashboard=organisation&q=example&limit=1&offset=1',self.staff)
        self.assertNotEqual(r.json()['items'][0]['id'],r2.json()['items'][0]['id'])
        async with self.sessions() as db:
            c=await db.get(Case,self.case.id);c.assigned_lawyer_id=self.stranger.id;await db.commit()
        self.assertEqual((await self.get('search?dashboard=lawyer&q=A-TEST',self.lawyer)).json()['total'],0)

    async def test_notifications_read_preferences_and_isolation(self):
        r=await self.get('notifications?dashboard=survivor',self.survivor)
        self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['unread_count'],1)
        event=r.json()['items'][0]['id']
        r=await self.client.post('/workspace/notifications/read?dashboard=survivor',headers=self.auth(self.survivor),json={'ids':[event]})
        self.assertEqual(r.json()['unread_count'],0)
        self.assertEqual((await self.get('notifications?dashboard=survivor',self.survivor)).json()['unread_count'],0)
        self.assertEqual((await self.get('notifications?dashboard=organisation',self.staff)).json()['unread_count'],1)
        r=await self.client.post('/workspace/notifications/read?dashboard=lawyer',headers=self.auth(self.stranger),json={'ids':[event]})
        self.assertEqual(r.status_code,404)
        prefs={'cases':False,'messages':True,'feedback':True}
        self.assertEqual((await self.client.patch('/workspace/preferences',headers=self.auth(self.survivor),json=prefs)).json(),prefs)
        self.assertEqual((await self.get('notifications?dashboard=survivor',self.survivor)).json()['items'],[])
        self.assertTrue((await self.get('preferences',self.staff)).json()['cases'])
        self.assertEqual((await self.client.patch('/workspace/preferences',headers=self.auth(self.survivor),json={**prefs,'role':'organisation'})).status_code,422)

    async def test_current_messages_and_no_internal_feedback_leak(self):
        async with self.sessions() as db:
            c=Conversation(case_id=self.case.id,created_by_id=self.lawyer.id,case_thread_key=f'{self.case.id}:{self.lawyer.id}:one')
            db.add(c);await db.flush()
            db.add(ConversationParticipant(conversation_id=c.id,user_id=self.survivor.id))
            db.add(Message(conversation_id=c.id,sender_id=self.lawyer.id,content='Private message'))
            t=FeedbackTicket(reporter_id=self.survivor.id,organization_key='default',dashboard='survivor',category='bug',title='Test',description='Feedback test',request_digest='test')
            db.add(t);await db.flush()
            db.add(FeedbackEntry(ticket_id=t.id,author_id=self.staff.id,body='INTERNAL SECRET',internal=True))
            await db.commit();tid=t.id
        r=(await self.get('notifications?dashboard=survivor',self.survivor)).json()
        self.assertEqual(sum(i['category']=='messages' for i in r['items']),1)
        self.assertEqual(sum(i['category']=='feedback' for i in r['items']),0)
        self.assertNotIn('Private message',str(r));self.assertNotIn('INTERNAL SECRET',str(r))
        # A multi-role/developer survivor must not carry private message alerts into the staff dashboard.
        with patch('workspace.router.has_role', return_value=True):
            org=(await self.get('notifications?dashboard=organisation',self.survivor)).json()
        self.assertEqual(sum(i['category']=='messages' for i in org['items']),0)
        async with self.sessions() as db:
            db.add(FeedbackEntry(ticket_id=tid,author_id=self.staff.id,body='Public reply',internal=False));await db.commit()
        self.assertEqual(sum(i['category']=='feedback' for i in (await self.get('notifications?dashboard=survivor',self.survivor)).json()['items']),1)
        async with self.sessions() as db:
            c=await db.get(Case,self.case.id);c.lawyer_sharing_allowed=False;await db.commit()
        self.assertEqual(sum(i['category']=='messages' for i in (await self.get('notifications?dashboard=survivor',self.survivor)).json()['items']),0)
        self.assertEqual((await self.get('notifications?dashboard=lawyer',self.lawyer)).json()['items'],[])

    async def test_profile_update_is_self_only_and_rejects_privilege_changes(self):
        r=await self.client.patch('/users/me',headers=self.auth(self.survivor),json={'first_name':' Updated ', 'last_name':' Tester '})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['first_name'],'Updated')
        self.assertEqual(r.json()['role'],'survivor')
        for payload in [{'role':'organisation'}, {'organization_key':'outside'}, {'email':'other@example.com'}, {'first_name':' '}, {'last_name':'x'*256}]:
            r=await self.client.patch('/users/me',headers=self.auth(self.survivor),json=payload)
            self.assertEqual(r.status_code,422,r.text)
        async with self.sessions() as db:
            self.assertIsNone((await db.get(User,self.staff.id)).first_name)

    async def test_lawyer_stage_filter_is_scoped_and_counts_match(self):
        for stage,count in [('closed',0),('lawyer_assigned',1)]:
            r=await self.client.get('/review/legal/cases?case_status='+stage,headers=self.auth(self.lawyer))
            self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['total'],count)
            self.assertEqual(len(r.json()['items']),count)
        r=await self.client.get('/review/legal/cases?case_status=lawyer_assigned',headers=self.auth(self.stranger))
        self.assertEqual(r.json()['total'],0)
        r=await self.client.get('/review/legal/cases?case_status=draft',headers=self.auth(self.lawyer))
        self.assertEqual(r.status_code,422)

    async def test_profile_alias_is_saved_trimmed_and_synchronizes_case_aliases(self):
        async with self.sessions() as db:
            case = await db.get(Case, self.case.id)
            case.survivor_alias = 'Existing case alias'
            await db.commit()
        headers = self.auth(self.survivor)
        r = await self.client.patch('/users/me', headers=headers, json={'survivor_alias': '  Riverbird  '})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['survivor_alias'], 'Riverbird')
        self.assertIsNone(r.json()['first_name'])
        self.assertEqual((await self.client.get('/users/me', headers=headers)).json()['survivor_alias'], 'Riverbird')
        async with self.sessions() as db:
            case = await db.get(Case, self.case.id)
            self.assertEqual(case.survivor_alias, 'Riverbird')
            updated_at = case.last_updated
        await self.client.patch('/users/me', headers=headers, json={'survivor_alias': 'Riverbird'})
        async with self.sessions() as db:
            self.assertEqual((await db.get(Case, self.case.id)).last_updated, updated_at)
        await self.client.patch('/users/me', headers=headers, json={'first_name': 'Private'})
        self.assertEqual((await self.client.get('/users/me', headers=headers)).json()['survivor_alias'], 'Riverbird')
        r = await self.client.patch('/users/me', headers=headers, json={'survivor_alias': None})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()['survivor_alias'])
        async with self.sessions() as db:
            self.assertIsNone((await db.get(Case, self.case.id)).survivor_alias)
            self.assertIsNone((await db.get(User, self.staff.id)).survivor_alias)

    async def test_profile_alias_rejects_invalid_values_and_other_roles(self):
        for value in ['', ' ', 'x' * 121, 'two\nlines', 'hidden\x00value']:
            r = await self.client.patch('/users/me', headers=self.auth(self.survivor), json={'survivor_alias': value})
            self.assertEqual(r.status_code, 422, r.text)
        for user in [self.lawyer, self.staff]:
            r = await self.client.patch('/users/me', headers=self.auth(user), json={'survivor_alias': 'Other alias', 'first_name': 'Unchanged'})
            self.assertEqual(r.status_code, 403, r.text)
            self.assertIsNone((await self.client.get('/users/me', headers=self.auth(user))).json()['first_name'])
        self.assertEqual((await self.client.patch('/users/me', json={'survivor_alias': 'River'})).status_code, 401)
