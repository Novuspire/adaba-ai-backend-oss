import unittest
from datetime import datetime, timezone, timedelta
from sqlalchemy import select
import test_preparation_documents as fixtures
from cases.models.cases import Case, CaseStatus
from users.models.users import User
from users.models.lawyer_profile import LawyerProfile
from triage.models import TriageJob


class OrganisationDashboardTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown = fixtures.PreparationDocumentTests.asyncTearDown
    auth = fixtures.PreparationDocumentTests.auth

    async def dashboard(self, user=None):
        return await self.client.get('/review/organisation/dashboard', headers=self.auth(user or self.staff))

    async def test_counts_use_whole_scoped_queue_and_current_assignments(self):
        async with self.sessions() as db:
            for number in range(7):
                db.add(Case(case_no=f'UNASSIGNED-{number}', user_id=self.owner.id, status=CaseStatus.SUBMITTED,
                    submitted_at=datetime(2026, 10, 1, number, tzinfo=timezone.utc), survivor_alias=f'Fictional alias {number}'))
            db.add(Case(case_no='REVIEW', user_id=self.owner.id, status=CaseStatus.UNDER_REVIEW))
            db.add(Case(case_no='CLOSED', user_id=self.owner.id, status=CaseStatus.CLOSED, assigned_lawyer_id=self.lawyer.id))
            db.add(Case(case_no='READY', user_id=self.owner.id, status=CaseStatus.COURT_READY, assigned_lawyer_id=self.lawyer.id))
            db.add(Case(case_no='CLOSED-UNASSIGNED', user_id=self.owner.id, status=CaseStatus.CLOSED))
            db.add(Case(case_no='READY-UNASSIGNED', user_id=self.owner.id, status=CaseStatus.COURT_READY))
            draft = Case(case_no='PRIVATE-DRAFT', user_id=self.owner.id, status=CaseStatus.DRAFT,
                         assigned_lawyer_id=self.lawyer.id, survivor_alias='Private draft alias')
            db.add(draft)
            db.add(Case(case_no='SECOND-DRAFT', user_id=self.owner.id, status=CaseStatus.DRAFT))
            db.add(Case(case_no='FOREIGN', user_id=self.owner.id, status=CaseStatus.SUBMITTED, organization_key='other', assigned_lawyer_id=self.lawyer.id))
            db.add(Case(case_no='FOREIGN-DRAFT', user_id=self.owner.id, status=CaseStatus.DRAFT, organization_key='other'))
            db.add(User(email='empty-lawyer@example.com', role='lawyer', first_name='Unverified'))
            db.add(User(email='new-survivor@example.com'))
            db.add(User(email='other-survivor@example.com', organization_key='other'))
            await db.commit()
        response = await self.dashboard()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers['cache-control'], 'private, no-store')
        data = response.json()
        self.assertEqual(data['counts'], {'new_submissions': 7, 'awaiting_assignment': 8, 'active': 11,
                         'closed': 2, 'survivor_accounts': 2, 'accounts_without_reports': 1, 'draft_reports': 2})
        for private_value in (str(draft.id), 'PRIVATE-DRAFT', 'Private draft alias', 'new-survivor@example.com'):
            self.assertNotIn(private_value, response.text)
        draft_detail = await self.client.get(f'/review/cases/{draft.id}', headers=self.auth(self.staff))
        self.assertEqual(draft_detail.status_code, 404)
        queue = (await self.client.get('/review/organisation/cases?filter=unassigned', headers=self.auth(self.staff))).json()
        self.assertEqual(queue['total'], data['counts']['awaiting_assignment'])
        self.assertEqual(len(data['awaiting_cases']), 5)
        self.assertEqual(data['awaiting_cases'][0]['id'], queue['items'][0]['id'])
        self.assertEqual(next(item for item in data['awaiting_cases'] if item['case_no'].startswith('UNASSIGNED-'))['case_no'], 'UNASSIGNED-6')
        self.assertEqual(next(item for item in data['awaiting_cases'] if item['case_no'] == 'UNASSIGNED-6')['alias'], 'Fictional alias 6')
        self.assertIsNone(data['awaiting_cases'][0]['priority'])
        self.assertNotIn('summary', data['awaiting_cases'][0])
        self.assertEqual(len(data['lawyer_workload']), 2)
        assigned = next(item for item in data['lawyer_workload'] if item['id'] == str(self.lawyer.id))
        self.assertEqual(assigned['active_cases'], 2)
        self.assertTrue(assigned['verified'])
        self.assertFalse(next(item for item in data['lawyer_workload'] if item['id'] != str(self.lawyer.id))['verified'])
        self.assertLessEqual(len(data['attention']), 5)

    async def test_role_scope_and_empty_state(self):
        self.assertEqual((await self.client.get('/review/organisation/dashboard')).status_code, 401)
        for user in (self.owner, self.lawyer):
            self.assertEqual((await self.dashboard(user)).status_code, 403)
        data = (await self.dashboard(self.other)).json()
        self.assertEqual(data['counts'], {'new_submissions': 0, 'awaiting_assignment': 0, 'active': 0, 'closed': 0,
                         'survivor_accounts': 0, 'accounts_without_reports': 0, 'draft_reports': 0})
        self.assertEqual(data['awaiting_cases'], [])
        self.assertEqual(data['lawyer_workload'], [])
        self.assertEqual(data['attention'], [])

    async def test_assignment_and_closure_update_totals_queue_and_workload(self):
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            case.assigned_lawyer_id = None
            case.status = CaseStatus.SUBMITTED
            await db.commit()
        before = (await self.dashboard()).json()
        self.assertEqual(before['counts']['awaiting_assignment'], 1)
        self.assertEqual(before['lawyer_workload'][0]['active_cases'], 0)
        assigned = await self.client.put(self.base+'/assignment', headers=self.auth(self.staff),
            json={'lawyer_id': str(self.lawyer.id), 'expected_lawyer_id': None})
        self.assertEqual(assigned.status_code, 200, assigned.text)
        after = (await self.dashboard()).json()
        self.assertEqual(after['counts']['new_submissions'], 0)
        self.assertEqual(after['counts']['awaiting_assignment'], 0)
        self.assertEqual(after['awaiting_cases'], [])
        self.assertEqual(after['lawyer_workload'][0]['active_cases'], 1)
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            case.status = CaseStatus.CLOSED
            await db.commit()
        closed = (await self.dashboard()).json()
        self.assertEqual(closed['counts']['active'], 0)
        self.assertEqual(closed['counts']['closed'], 1)
        self.assertEqual(closed['lawyer_workload'][0]['active_cases'], 0)

    async def test_attention_uses_latest_job_and_real_blockers_only(self):
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            case.status = CaseStatus.CLOSED
            high = Case(case_no='HIGH', user_id=self.owner.id, status=CaseStatus.SUBMITTED, priority='High',
                        submission_consent_id=case.submission_consent_id, lawyer_sharing_allowed=True)
            blocked = Case(case_no='BLOCKED', user_id=self.owner.id, status=CaseStatus.SUBMITTED, lawyer_sharing_allowed=False)
            recovered = Case(case_no='RECOVERED', user_id=self.owner.id, status=CaseStatus.LAWYER_ASSIGNED, assigned_lawyer_id=self.lawyer.id)
            failed = Case(case_no='FAILED', user_id=self.owner.id, status=CaseStatus.LAWYER_ASSIGNED, assigned_lawyer_id=self.lawyer.id)
            db.add_all([high, blocked, recovered, failed]); await db.flush()
            now = datetime.now(timezone.utc)
            for row, status, stamp, digest in [(recovered, 'failed', now-timedelta(minutes=2), 'old'),
                (recovered, 'complete', now, 'current'), (failed, 'failed', now, 'failed')]:
                db.add(TriageJob(case_id=row.id, snapshot_digest=digest, snapshot={}, status=status,
                    available_after=now, date_added=stamp, error_code='PRIVATE_DIAGNOSTIC'))
            await db.commit()
        data = (await self.dashboard()).json()
        self.assertEqual({item['case_no']:item['reason'] for item in data['attention']},
            {'HIGH':'high_priority_unassigned', 'BLOCKED':'sharing_required', 'FAILED':'assessment_failed'})
        self.assertNotIn('PRIVATE_DIAGNOSTIC', str(data))
        missing = next(item for item in data['awaiting_cases'] if item['case_no'] == 'BLOCKED')
        self.assertIsNone(missing['submitted_at'])
