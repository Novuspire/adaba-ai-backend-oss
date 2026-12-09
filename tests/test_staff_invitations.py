import hashlib
import unittest
from datetime import timedelta
from unittest.mock import patch, AsyncMock
from urllib.parse import urlsplit, parse_qs
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from includes.utils.database import Base, auto_discover_models, get_db
from includes.utils.security import create_access_token, hash_password, verify_password
from includes.services.messaging.email.schemas import EmailResponse
from main import app
from users.models.users import User
from users.models.invitations import StaffInvitation
from users.routers.invitations import utcnow


class StaffInvitationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        auto_discover_models()
        self.engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.ids = {}
        async with self.sessions() as db:
            for name, role, org in [('staff','organisation','default'),('other','organisation','other'),('manager','organisation','default'),('lawyer','lawyer','default'),('survivor','survivor','default')]:
                u=User(email=name+'@example.com', role=role, organization_key=org, password_hash=hash_password('Original-password-123'))
                db.add(u);await db.flush();self.ids[name]=u.id
            await db.commit()
        async def database():
            async with self.sessions() as db:
                try:
                    yield db
                    await db.commit()
                except Exception:
                    await db.rollback();raise
        app.dependency_overrides[get_db]=database
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test')
        self.mail=AsyncMock()
        self.mail.send_simple.return_value=EmailResponse(success=True,provider='resend')
        self.mail_patch=patch('users.routers.invitations.get_email_service',return_value=self.mail);self.mail_patch.start()
        self.provider_patch=patch('users.routers.invitations.email_settings.provider','resend');self.provider_patch.start()

    async def asyncTearDown(self):
        self.mail_patch.stop();self.provider_patch.stop();app.dependency_overrides.clear()
        await self.client.aclose();await self.engine.dispose()

    def headers(self,name):
        return {'Authorization':'Bearer '+create_access_token(str(self.ids[name]))}

    async def invite(self,email='new@example.com',role='lawyer'):
        r=await self.client.post('/staff/invitations',json={'email':email,'role':role},headers=self.headers('staff'))
        self.assertEqual(r.status_code,201,r.text)
        text=self.mail.send_simple.call_args.kwargs['text']
        link=text.split('Accept your invitation: ')[1].split('\n')[0]
        token=parse_qs(urlsplit(link).fragment)['token'][0]
        return r.json(),token

    async def test_new_lawyer_and_staff_choose_password_and_sign_in(self):
        for role in ('lawyer','organisation'):
            invite,token=await self.invite(role+'-new@example.com',role)
            self.assertNotIn(token,str(invite))
            async with self.sessions() as db:
                record=await db.scalar(select(StaffInvitation).where(StaffInvitation.email==invite['email']))
                self.assertEqual(record.token_hash,hashlib.sha256(token.encode()).hexdigest())
            preview=await self.client.post('/auth/invitations/preview',json={'token':token})
            self.assertFalse(preview.json()['existing_account'])
            accepted=await self.client.post('/auth/invitations/accept',json={'token':token,'password':'Chosen-password-123','first_name':'Test','last_name':'Invite'})
            self.assertEqual(accepted.status_code,200,accepted.text)
            signin=await self.client.post('/auth/signin',json={'email':invite['email'],'password':'Chosen-password-123'})
            self.assertEqual(signin.status_code,200,signin.text)
            self.assertEqual(signin.json()['user']['role'],role)
            if role == 'lawyer':
                profile=await self.client.get('/lawyer/profile',headers={'Authorization':'Bearer '+signin.json()['access_token']})
                self.assertEqual(profile.json()['status'],'unverified')
                self.assertEqual(len(profile.json()['missing_fields']),6)
            self.assertEqual((await self.client.post('/auth/invitations/accept',json={'token':token})).status_code,410)

    async def test_existing_account_requires_same_authenticated_identity_and_keeps_password(self):
        invite,token=await self.invite('survivor@example.com','organisation')
        self.assertTrue((await self.client.post('/auth/invitations/preview',json={'token':token})).json()['existing_account'])
        for headers in ({},self.headers('lawyer')):
            r=await self.client.post('/auth/invitations/accept',json={'token':token},headers=headers)
            self.assertEqual(r.status_code,403)
        changed=await self.client.post('/auth/invitations/accept',json={'token':token,'password':'Replacement-password'},headers=self.headers('survivor'))
        self.assertEqual(changed.status_code,422)
        accepted=await self.client.post('/auth/invitations/accept',json={'token':token},headers=self.headers('survivor'))
        self.assertEqual(accepted.status_code,200,accepted.text)
        async with self.sessions() as db:
            u=await db.get(User,self.ids['survivor']);self.assertTrue(verify_password('Original-password-123',u.password_hash));self.assertEqual(u.role,'organisation')

    async def test_scope_roles_and_caller_fields(self):
        for who in ('survivor','lawyer'):
            for method in ('get','post'):
                kwargs={'headers':self.headers(who)}
                if method=='post':kwargs['json']={'email':'new@example.com','role':'lawyer'}
                self.assertEqual((await getattr(self.client,method)('/staff/invitations',**kwargs)).status_code,403)
        self.assertEqual((await self.client.get('/staff/invitations')).status_code,401)
        item,token=await self.invite()
        self.assertEqual((await self.client.get('/staff/invitations',headers=self.headers('other'))).json(),[])
        self.assertEqual((await self.client.post(f"/staff/invitations/{item['id']}/revoke",headers=self.headers('other'))).status_code,404)
        for payload in ({'email':'x@example.com','role':'admin'},{'email':'x@example.com','role':'lawyer','organization_key':'other'}):
            self.assertEqual((await self.client.post('/staff/invitations',json=payload,headers=self.headers('staff'))).status_code,422)
        self.assertEqual((await self.client.post('/auth/invitations/accept',json={'token':token,'role':'organisation'})).status_code,422)
        self.assertEqual((await self.client.post('/staff/invitations',json={'email':'other@example.com','role':'organisation'},headers=self.headers('staff'))).status_code,409)

    async def test_expiry_revocation_resend_and_one_time_use(self):
        item,old=await self.invite()
        self.assertEqual((await self.client.post(f"/staff/invitations/{item['id']}/resend",headers=self.headers('staff'))).status_code,429)
        async with self.sessions() as db:
            record=await db.scalar(select(StaffInvitation));record.expires_at=utcnow()-timedelta(seconds=1);record.last_sent_at=utcnow()-timedelta(minutes=2);await db.commit()
        self.assertEqual((await self.client.post('/auth/invitations/preview',json={'token':old})).status_code,410)
        self.assertEqual((await self.client.post(f"/staff/invitations/{item['id']}/resend",headers=self.headers('staff'))).status_code,200)
        text=self.mail.send_simple.call_args.kwargs['text'];new=parse_qs(urlsplit(text.split('Accept your invitation: ')[1].split('\n')[0]).fragment)['token'][0]
        self.assertNotEqual(old,new)
        self.assertEqual((await self.client.post('/auth/invitations/preview',json={'token':old})).status_code,410)
        self.assertEqual((await self.client.post('/auth/invitations/preview',json={'token':new})).status_code,200)
        await self.client.post(f"/staff/invitations/{item['id']}/revoke",headers=self.headers('staff'))
        self.assertEqual((await self.client.post('/auth/invitations/accept',json={'token':new})).status_code,410)
        replacement,_=await self.invite(role='organisation')
        self.assertEqual(replacement['role'],'organisation')
        self.assertEqual((await self.client.post('/auth/invitations/preview',json={'token':new})).status_code,410)

    async def test_delivery_failure_and_console_do_not_create_usable_invitation(self):
        self.mail.send_simple.return_value=EmailResponse(success=False,provider='resend',error='private provider error')
        r=await self.client.post('/staff/invitations',json={'email':'new@example.com','role':'lawyer'},headers=self.headers('staff'))
        self.assertEqual(r.status_code,502);self.assertNotIn('private',r.text)
        self.assertEqual((await self.client.get('/staff/invitations',headers=self.headers('staff'))).json(),[])
        with patch('users.routers.invitations.email_settings.provider','console'):
            r=await self.client.post('/staff/invitations',json={'email':'new@example.com','role':'lawyer'},headers=self.headers('staff'))
            self.assertEqual(r.status_code,503)

    async def test_lost_inviter_role_invalidates_link(self):
        item,token=await self.invite()
        async with self.sessions() as db:
            u=await db.get(User,self.ids['staff']);u.role='survivor'
            invitation=await db.scalar(select(StaffInvitation));invitation.last_sent_at=utcnow()-timedelta(minutes=2)
            await db.commit()
        self.assertEqual((await self.client.post('/auth/invitations/preview',json={'token':token})).status_code,410)
        resent=await self.client.post(f"/staff/invitations/{item['id']}/resend",headers=self.headers('manager'))
        self.assertEqual(resent.status_code,200,resent.text)
        async with self.sessions() as db:
            invitation=await db.scalar(select(StaffInvitation));self.assertEqual(invitation.invited_by_id,self.ids['manager'])

    async def test_lawyer_invitation_requires_fresh_profile_completion(self):
        from users.models.lawyer_profile import LawyerProfile
        fields={'country':'Test Country','city':'Test City','professional_title':'Lawyer','practising_jurisdiction':'TEST','registration_body':'Fictional Registry','registration_number':'TEST-001'}
        async with self.sessions() as db:
            db.add(LawyerProfile(user_id=self.ids['survivor'],verified_at=utcnow(),**fields));await db.commit()
        _,token=await self.invite('survivor@example.com','lawyer')
        accepted=await self.client.post('/auth/invitations/accept',json={'token':token},headers=self.headers('survivor'))
        self.assertEqual(accepted.status_code,200,accepted.text)
        profile=await self.client.get('/lawyer/profile',headers=self.headers('survivor'))
        self.assertEqual(profile.json()['status'],'unverified')
        saved=await self.client.put('/lawyer/profile',json=fields,headers=self.headers('survivor'))
        self.assertEqual(saved.json()['status'],'verified')

    async def test_invitation_profile_directory_assignment_and_lawyer_workspace_agree(self):
        from cases.consent import accept_consent, LegacyConsentAcceptance as ConsentAcceptance
        from cases.models.cases import Case, CaseStatus
        item, token = await self.invite('invited-lawyer@example.com')
        accepted = await self.client.post('/auth/invitations/accept', json={
            'token': token, 'password': 'Fictional-password-123', 'first_name': 'Fictional', 'last_name': 'Lawyer'})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        login = await self.client.post('/auth/signin', json={'email': item['email'], 'password': 'Fictional-password-123'})
        self.assertEqual(login.status_code, 200, login.text)
        invited_auth = {'Authorization': 'Bearer ' + login.json()['access_token']}
        invited_id = login.json()['user']['id']
        invitations = (await self.client.get('/staff/invitations', headers=self.headers('staff'))).json()
        self.assertEqual(next(row for row in invitations if row['id'] == item['id'])['status'], 'accepted')
        directory = (await self.client.get('/staff/lawyers', headers=self.headers('staff'))).json()
        self.assertEqual(next(row for row in directory if row['id'] == invited_id)['profile']['status'], 'unverified')
        self.assertEqual((await self.client.get('/review/legal/cases', headers=invited_auth)).json()['total'], 0)
        async with self.sessions() as db:
            owner = await db.get(User, self.ids['survivor'])
            receipt = await accept_consent(ConsentAcceptance(version='2026-11-15-v2', aiDisclosureVersion="2026-11-15", recordedTranscription=True, encryptedStorage=True,
                aiAndLawyerReview=True, editBeforeSubmission=True, legalSupportSharing=True), db, owner)
            case = Case(case_no='FICTIONAL-INVITE', user_id=owner.id, status=CaseStatus.SUBMITTED,
                submission_consent_id=receipt.id, lawyer_sharing_allowed=True, survivor_alias='Fictional survivor')
            db.add(case)
            unrelated = Case(case_no='FICTIONAL-OTHER', user_id=owner.id, status=CaseStatus.LAWYER_ASSIGNED,
                submission_consent_id=receipt.id, lawyer_sharing_allowed=True, assigned_lawyer_id=self.ids['lawyer'])
            db.add(unrelated)
            await db.commit()
            case_id, other_id = str(case.id), str(unrelated.id)
        assignment = {'lawyer_id': invited_id, 'expected_lawyer_id': None}
        path = f'/review/cases/{case_id}/assignment'
        self.assertEqual((await self.client.put(path, headers=self.headers('staff'), json=assignment)).status_code, 422)
        fields = {'country': 'Test Country', 'city': 'Test City', 'professional_title': 'Fictional lawyer',
            'practising_jurisdiction': 'TEST', 'registration_body': 'Fictional registry', 'registration_number': 'TEST-001'}
        saved = await self.client.put('/lawyer/profile', headers=invited_auth, json=fields)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['status'], 'verified')
        directory = (await self.client.get('/staff/lawyers', headers=self.headers('staff'))).json()
        profile = next(row for row in directory if row['id'] == invited_id)
        self.assertEqual(profile['profile'], saved.json())
        self.assertIsNotNone(profile['profile_updated_at'])
        options = (await self.client.get('/review/organisation/options', headers=self.headers('staff'))).json()
        self.assertIn(invited_id, [row['id'] for row in options['lawyers']])
        assigned = await self.client.put(path, headers=self.headers('staff'), json=assignment)
        self.assertEqual(assigned.status_code, 200, assigned.text)
        directory = (await self.client.get('/staff/lawyers', headers=self.headers('staff'))).json()
        member = next(row for row in directory if row['id'] == invited_id)
        self.assertEqual([row['id'] for row in member['assigned_cases']], [case_id])
        page = (await self.client.get('/review/legal/cases', headers=invited_auth)).json()
        self.assertEqual([row['id'] for row in page['items']], [case_id])
        self.assertEqual((await self.client.get(f'/review/legal/cases/{case_id}', headers=invited_auth)).status_code, 200)
        self.assertEqual((await self.client.get(f'/review/legal/cases/{other_id}', headers=invited_auth)).status_code, 404)
        self.assertEqual((await self.client.get(f'/review/legal/cases/{case_id}', headers=self.headers('lawyer'))).status_code, 404)
        # A stale staff tab using the lawyer's session must be denied, never look like a pending invite.
        self.assertEqual((await self.client.get('/staff/invitations', headers=invited_auth)).status_code, 403)
        self.assertEqual((await self.client.get('/staff/lawyers', headers=invited_auth)).status_code, 403)
