import unittest
from uuid import uuid4
import test_preparation_documents as fixtures
from cases.models.cases import Case
from users.models.users import User

class CaseCommunicationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown=fixtures.PreparationDocumentTests.asyncTearDown
    auth=fixtures.PreparationDocumentTests.auth

    async def test_clarification_can_reference_shared_survivor_event_without_ai_assessment(self):
        from cases.models.timeline import TimelineRevision
        async with self.sessions() as db:
            db.add(TimelineRevision(case_id=self.case_id, version=1, author_id=self.owner.id,
                assessment_id=None, status='survivor_confirmed', events=[
                    {'id':'saved-event', 'text':'Fictional customers reported the copied account.', 'reported_time':'25 November'}]))
            # Private drafts must never become lawyer-visible clarification context.
            db.add(TimelineRevision(case_id=self.case_id, version=2, author_id=self.owner.id,
                assessment_id=None, status='private_draft', events=[{'id':'private-event','text':'PRIVATE DRAFT'}]))
            await db.commit()
        request = {'kind':'clarification', 'timeline_version':1, 'timeline_event_id':'saved-event', 'assessment_id':None}
        sent = await self.message(self.lawyer, 'Which customer contacted you first?', **request)
        self.assertEqual(sent.status_code, 201, sent.text)
        self.assertIn('25 November', sent.json()['text'])
        self.assertIn('Fictional customers reported the copied account.', sent.json()['text'])
        self.assertNotIn('PRIVATE DRAFT', sent.text)
        survivor = (await self.client.get(f'/cases/{self.case_id}/communication', headers=self.auth(self.owner))).json()
        self.assertIn('Which customer contacted you first?', survivor['messages'][0]['text'])
        self.assertEqual((await self.message(self.owner, **request)).status_code, 403)
        self.assertEqual((await self.message(self.lawyer, **{**request, 'timeline_version':2, 'timeline_event_id':'private-event'})).status_code, 409)
        self.assertEqual((await self.message(self.lawyer, **{**request, 'timeline_event_id':'other-event'})).status_code, 422)
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            self.assertTrue(case.action_needed)
            db.add(TimelineRevision(case_id=self.case_id, version=3, author_id=self.owner.id, status='survivor_confirmed',
                events=[{'id':'saved-event', 'text':'Changed shared account.'}]))
            await db.commit()
        self.assertEqual((await self.message(self.lawyer, **request)).status_code, 409)

    async def message(self,user,content='Fictional question',**extra):
        return await self.client.post(f'/cases/{self.case_id}/communication',headers=self.auth(user),json={'content':content,'request_id':str(uuid4()),'assignment_token':(await self.client.get(f'/cases/{self.case_id}/communication',headers=self.auth(user))).json().get('assignment_token','unavailable'),**extra})

    async def test_two_way_messages_retry_read_receipt_and_identity(self):
        path=f'/cases/{self.case_id}/communication'
        payload={'content':'Fictional lawyer question','request_id':str(uuid4()),'assignment_token':f'{self.case_id}:{self.lawyer.id}:initial'}
        sent=await self.client.post(path,headers=self.auth(self.lawyer),json=payload)
        self.assertEqual(sent.status_code,201,sent.text)
        retry=await self.client.post(path,headers=self.auth(self.lawyer),json=payload)
        self.assertEqual(sent.json()['id'],retry.json()['id'])
        wrong=await self.client.post(path,headers=self.auth(self.lawyer),json={**payload,'content':'Changed'})
        self.assertEqual(wrong.status_code,409)
        survivor=(await self.client.get(path,headers=self.auth(self.owner))).json()
        self.assertEqual(len(survivor['messages']),1)
        self.assertFalse(survivor['messages'][0]['from_me'])
        self.assertTrue(survivor['messages'][0]['is_unread'])
        self.assertNotIn(self.owner.email,str(survivor))
        reply=await self.message(self.owner,'Fictional survivor reply')
        self.assertEqual(reply.status_code,201,reply.text)
        lawyer=(await self.client.get(path,headers=self.auth(self.lawyer))).json()
        self.assertEqual(lawyer['conversation_id'],survivor['conversation_id'])
        self.assertEqual(lawyer['messages'][-1]['sender_label'],'Survivor FICTIONAL-DOCS')
        self.assertFalse(lawyer['messages'][0]['is_unread'])
        self.assertTrue(lawyer['messages'][-1]['is_unread'])
        self.assertEqual((await self.client.get('/review/legal/dashboard',headers=self.auth(self.lawyer))).json()['unread_messages'],1)
        self.assertEqual((await self.client.post(path+'/read',headers=self.auth(self.lawyer),json={'through_message_id':reply.json()['id']})).status_code,200)
        self.assertEqual((await self.client.get('/review/legal/dashboard',headers=self.auth(self.lawyer))).json()['unread_messages'],0)
        self.assertFalse((await self.client.get(path,headers=self.auth(self.lawyer))).json()['messages'][-1]['is_unread'])
        self.assertTrue((await self.client.get(path,headers=self.auth(self.owner))).json()['messages'][0]['is_unread'])
        self.assertEqual((await self.message(self.lawyer,sender_id=str(self.owner.id))).status_code,422)

    async def test_assignment_sharing_and_old_conversation_routes_revoke_access(self):
        path=f'/cases/{self.case_id}/communication'
        await self.message(self.lawyer)
        old=(await self.client.get(path,headers=self.auth(self.owner))).json()['conversation_id']
        async with self.sessions() as db:
            other=User(email='replacement@example.com',role='lawyer');db.add(other);await db.flush()
            case=await db.get(Case,self.case_id);case.assigned_lawyer_id=other.id;case.assignment_revision=str(uuid4());await db.commit()
        for url in [path,f'/conversations/{old}',f'/conversations/{old}/messages']:
            self.assertEqual((await self.client.get(url,headers=self.auth(self.lawyer))).status_code,404)
        self.assertEqual((await self.message(self.lawyer)).status_code,404)
        self.assertEqual((await self.client.get(path,headers=self.auth(other))).json()['messages'],[])
        self.assertEqual((await self.message(self.owner,assignment_token=f'{self.case_id}:{self.lawyer.id}:initial')).status_code,409)
        await self.message(other,'New assignment question')
        self.assertEqual(len((await self.client.get(path,headers=self.auth(self.owner))).json()['messages']),1)
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.assigned_lawyer_id=self.lawyer.id;case.assignment_revision=str(uuid4());await db.commit()
        self.assertEqual((await self.client.get(f'/conversations/{old}/messages',headers=self.auth(self.lawyer))).status_code,404)
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.lawyer_sharing_allowed=False;await db.commit()
        self.assertEqual((await self.client.get(path,headers=self.auth(self.lawyer))).status_code,404)
        self.assertFalse((await self.client.get(path,headers=self.auth(self.owner))).json()['can_send'])
        self.assertEqual((await self.message(self.owner)).status_code,409)

    async def test_clarification_uses_current_server_event_and_staff_cannot_join(self):
        for actor in [self.staff,self.other]:
            self.assertEqual((await self.message(actor)).status_code,404)
        request={'kind':'clarification','assessment_id':str(self.record.id),'event_index':0}
        self.assertEqual((await self.message(self.owner,**request)).status_code,403)
        sent=await self.message(self.lawyer,**request)
        self.assertEqual(sent.status_code,201,sent.text)
        self.assertIn('Clarification requested',sent.json()['text'])
        self.assertEqual((await self.message(self.lawyer,**{**request,'assessment_id':str(uuid4())})).status_code,409)
        self.assertEqual((await self.message(self.lawyer,**{**request,'event_index':999})).status_code,422)
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.status='closed';await db.commit()
        self.assertEqual((await self.message(self.lawyer)).status_code,409)

    async def test_history_cursor_and_read_receipts_cannot_cross_threads(self):
        from messaging.models.message import Message
        from messaging.models.conversation import Conversation
        path=f'/cases/{self.case_id}/communication'
        first=await self.message(self.lawyer)
        thread=(await self.client.get(path,headers=self.auth(self.owner))).json()['conversation_id']
        from uuid import UUID
        async with self.sessions() as db:
            for index in range(55): db.add(Message(conversation_id=UUID(thread),sender_id=self.lawyer.id,receiver_id=self.owner.id,content=f'Fictional message {index}'))
            other=Conversation(created_by_id=self.other.id,title='Other private conversation');db.add(other);await db.flush()
            hidden=Message(conversation_id=other.id,sender_id=self.other.id,content='Unrelated');db.add(hidden);await db.commit();hidden_id=hidden.id
        latest=(await self.client.get(path,headers=self.auth(self.owner))).json()
        self.assertEqual(len(latest['messages']),50)
        self.assertTrue(latest['has_more'])
        older=(await self.client.get(path+'?before='+latest['messages'][0]['id'],headers=self.auth(self.owner))).json()
        self.assertEqual(len(older['messages']),6)
        self.assertFalse(older['has_more'])
        self.assertEqual((await self.client.get(path+f'?before={hidden_id}',headers=self.auth(self.owner))).status_code,404)
        self.assertEqual((await self.client.post(path+'/read',headers=self.auth(self.owner),json={'through_message_id':str(hidden_id)})).status_code,404)
