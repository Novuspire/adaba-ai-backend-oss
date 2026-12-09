"""Public lawyer registration and assignment eligibility, isolated from Neon."""
import unittest
from uuid import UUID
from includes.utils.database import get_db
from main import app
import test_preparation_documents as fixtures
from users.models.users import User
from test_lawyer_profile import FIELDS


class LawyerRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.PreparationDocumentTests.asyncSetUp(self)
        async def transactional_db():
            async with self.sessions() as db:
                try:
                    yield db
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise
        app.dependency_overrides[get_db] = transactional_db
    asyncTearDown = fixtures.PreparationDocumentTests.asyncTearDown
    auth = fixtures.PreparationDocumentTests.auth

    def payload(self, **changes):
        return dict(email='New.Lawyer@example.com', first_name=' Ada ', last_name=' Bello ', password='fictional-pass-123', **changes)

    async def test_registration_signin_profile_and_assignment(self):
        payload = self.payload()
        response = await self.client.post('/auth/signup/lawyer', json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        account = response.json()
        self.assertEqual(account['user']['role'], 'lawyer')
        self.assertEqual(account['user']['email'], 'new.lawyer@example.com')
        self.assertEqual(account['user']['first_name'], 'Ada')
        self.assertNotIn('password_hash', account['user'])
        headers = {'Authorization': 'Bearer '+account['access_token']}
        self.assertEqual((await self.client.get('/lawyer/profile', headers=headers)).json()['status'], 'unverified')
        assignment = {'lawyer_id': account['user']['id']}
        path = self.base+'/assignment'
        self.assertEqual((await self.client.put(path, headers=self.auth(self.staff), json=assignment)).status_code, 422)
        profile = await self.client.put('/lawyer/profile', headers=headers, json=FIELDS)
        self.assertEqual(profile.json()['status'], 'verified')
        self.assertEqual((await self.client.put(path, headers=self.auth(self.staff), json=assignment)).status_code, 200)
        self.assertEqual((await self.client.get(self.base+'/documents', headers=headers)).status_code, 200)
        self.assertEqual((await self.client.get('/staff/lawyers', headers=headers)).status_code, 403)
        signin = await self.client.post('/auth/signin', json={'email':account['user']['email'], 'password':payload['password']})
        self.assertEqual(signin.status_code, 200, signin.text)
        self.assertEqual(signin.json()['user']['role'], 'lawyer')
        async with self.sessions() as db:
            user = await db.get(User, UUID(account['user']['id']))
            self.assertEqual(user.organization_key, self.staff.organization_key)

    async def test_cannot_escalate_roles_or_convert_existing_account(self):
        for forged in ({'role':'organisation'}, {'organization_key':'other'}, {'verified_at':'2026-10-29'}):
            self.assertEqual((await self.client.post('/auth/signup/lawyer', json={**self.payload(), **forged})).status_code, 422)
        duplicate = {**self.payload(), 'email':self.owner.email.upper()}
        self.assertEqual((await self.client.post('/auth/signup/lawyer', json=duplicate)).status_code, 400)
        async with self.sessions() as db:
            self.assertEqual((await db.get(User,self.owner.id)).role, 'survivor')
        response = await self.client.post('/auth/signup', json=self.payload())
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()['user']['role'], 'survivor')

    async def test_invalid_password_and_names_and_case_insensitive_duplicate(self):
        for changes in ({'password':'short'}, {'password':'a'*73}, {'password':'é'*40}, {'first_name':'  '}):
            response = await self.client.post('/auth/signup/lawyer', json={**self.payload(), **changes})
            self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual((await self.client.post('/auth/signup/lawyer', json=self.payload())).status_code, 201)
        self.assertEqual((await self.client.post('/auth/signup/lawyer', json={**self.payload(), 'email':'NEW.LAWYER@example.com'})).status_code, 400)
