import unittest
from uuid import uuid4

import test_preparation_documents as fixtures


class SystemAuditAccessTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown = fixtures.PreparationDocumentTests.asyncTearDown
    auth = fixtures.PreparationDocumentTests.auth

    async def test_system_audit_requires_backend_operator_access(self):
        for path in ("/system/audit-logs", f"/system/audit-logs/{uuid4()}"):
            self.assertEqual((await self.client.get(path)).status_code, 401)
            for actor in (self.owner, self.lawyer, self.staff, self.other):
                response = await self.client.get(path, headers=self.auth(actor))
                self.assertEqual(response.status_code, 403)
