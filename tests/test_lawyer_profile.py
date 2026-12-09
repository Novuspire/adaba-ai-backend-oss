import unittest
from sqlalchemy import delete
import test_preparation_documents as fixtures
from users.models.lawyer_profile import LawyerProfile

FIELDS = {'country':'Fictional Country','city':'Fictional City','professional_title':'Legal practitioner',
    'practising_jurisdiction':'TEST jurisdiction','registration_body':'Fictional Bar','registration_number':'TEST-123'}


class LawyerProfileTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown=fixtures.PreparationDocumentTests.asyncTearDown
    auth=fixtures.PreparationDocumentTests.auth

    async def asyncSetUp(self):
        await fixtures.PreparationDocumentTests.asyncSetUp(self)
        async with self.sessions() as db:
            await db.execute(delete(LawyerProfile));await db.commit()

    async def profile(self):
        return await self.client.get('/lawyer/profile',headers=self.auth(self.lawyer))

    async def save(self,payload):
        return await self.client.put('/lawyer/profile',headers=self.auth(self.lawyer),json=payload)

    async def assign(self):
        return await self.client.put(self.base+'/assignment',headers=self.auth(self.staff),json={'lawyer_id':str(self.lawyer.id)})

    async def test_unverified_until_all_fields_complete_and_verified_status_is_server_owned(self):
        self.assertEqual((await self.profile()).json()['status'],'unverified')
        partial=await self.save({'country':'  Fictional Country  ','city':'   '})
        self.assertEqual(partial.status_code,200,partial.text)
        self.assertEqual(partial.json()['country'],'Fictional Country')
        self.assertEqual(partial.json()['status'],'unverified')
        self.assertIsNone(partial.json()['verified_at'])
        self.assertEqual((await self.assign()).status_code,422)
        options=(await self.client.get('/review/organisation/options',headers=self.auth(self.staff))).json()
        self.assertEqual(options['lawyers'],[])
        for forged in [{'status':'verified'},{'verified_at':'2026-10-15'},{'user_id':str(self.owner.id)},{'organization_key':'other'}]:
            self.assertEqual((await self.save({**FIELDS,**forged})).status_code,422)
        complete=await self.save(FIELDS)
        self.assertEqual(complete.status_code,200,complete.text)
        self.assertEqual(complete.json()['status'],'verified');self.assertIsNotNone(complete.json()['verified_at'])
        self.assertEqual((await self.profile()).json()['status'],'verified')
        self.assertEqual((await self.assign()).status_code,200)
        options=(await self.client.get('/review/organisation/options',headers=self.auth(self.staff))).json()
        self.assertEqual([x['id'] for x in options['lawyers']],[str(self.lawyer.id)])

    async def test_losing_required_field_blocks_new_assignments_but_retains_current_case_access(self):
        await self.save(FIELDS)
        await self.save({**FIELDS,'registration_number':'   '})
        self.assertEqual((await self.profile()).json()['status'],'unverified')
        self.assertEqual((await self.assign()).status_code,422)
        self.assertEqual((await self.client.get(self.base+'/documents',headers=self.auth(self.lawyer))).status_code,200)

    async def test_staff_directory_has_real_location_and_professional_details_scoped_to_organization(self):
        await self.save(FIELDS)
        directory=await self.client.get('/staff/lawyers',headers=self.auth(self.staff))
        self.assertEqual(directory.status_code,200,directory.text)
        member=directory.json()[0]
        self.assertEqual(member['id'],str(self.lawyer.id));self.assertEqual(member['profile']['status'],'verified')
        for name,value in FIELDS.items():self.assertEqual(member['profile'][name],value)
        self.assertEqual((await self.client.get('/staff/lawyers',headers=self.auth(self.other))).json(),[])
        for user in (self.owner,self.lawyer):
            self.assertEqual((await self.client.get('/staff/lawyers',headers=self.auth(user))).status_code,403)
        for user in (self.owner,self.staff,self.other):
            self.assertEqual((await self.client.put('/lawyer/profile',headers=self.auth(user),json=FIELDS)).status_code,403)
        self.assertEqual((await self.client.get('/lawyer/profile')).status_code,401)
