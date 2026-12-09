"""Regression checks for report receipt versus draft creation and later activity."""
import unittest
from datetime import datetime, timezone
import test_preparation_documents as fixtures
from cases.models.cases import Case, CaseStatus

class CaseOrderingTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown = fixtures.PreparationDocumentTests.asyncTearDown
    auth = fixtures.PreparationDocumentTests.auth

    async def test_submission_and_recent_assignment_order_before_pagination(self):
        def at(day): return datetime(2030, 1, day, tzinfo=timezone.utc)
        async with self.sessions() as db:
            for name, created, submitted, updated in [('OLD-DRAFT-NEW-REPORT', 1, 9, 9), ('NEWER-DRAFT-OLDER-REPORT', 5, 6, 10)]:
                db.add(Case(case_no=name, user_id=self.owner.id, status=CaseStatus.LAWYER_ASSIGNED,
                    date_added=at(created), submitted_at=at(submitted), last_updated=at(updated),
                    assigned_lawyer_id=self.lawyer.id, lawyer_sharing_allowed=True))
            await db.commit()
        own=await self.client.get('/cases', headers=self.auth(self.owner))
        self.assertEqual(own.status_code, 200, own.text)
        self.assertEqual(own.json()[0]['case_no'], 'OLD-DRAFT-NEW-REPORT')
        queue=await self.client.get('/review/organisation/cases?limit=1', headers=self.auth(self.staff))
        self.assertEqual(queue.status_code, 200, queue.text)
        self.assertEqual(queue.json()['items'][0]['case_no'], 'OLD-DRAFT-NEW-REPORT')
        recent=await self.client.get('/review/legal/cases?limit=1', headers=self.auth(self.lawyer))
        self.assertEqual(recent.status_code, 200, recent.text)
        self.assertEqual(recent.json()['items'][0]['case_no'], 'NEWER-DRAFT-OLDER-REPORT')
        reported=await self.client.get('/review/legal/cases?sort=reported&limit=1', headers=self.auth(self.lawyer))
        self.assertEqual(reported.json()['items'][0]['case_no'], 'OLD-DRAFT-NEW-REPORT')
