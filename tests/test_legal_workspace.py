import unittest
from uuid import uuid4
from sqlalchemy import select
import test_preparation_documents as fixtures
from cases.consent import CONSENT_VERSION
from cases.models.cases import Case,CaseStatus
from cases.models.triage import CaseAssessment, CaseConsent, LawyerAssignmentReview
from triage.models import TriageJob
from users.models.users import User

class LegalWorkspaceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown=fixtures.PreparationDocumentTests.asyncTearDown
    auth=fixtures.PreparationDocumentTests.auth

    async def test_short_ai_narrative_is_displayed_by_role_and_unavailable_without_consent(self):
        story = "They sent me repeated messages after I asked them to stop."
        brief = "The reporter described repeated unwanted contact."
        extra = "The contact continued after the reporter asked for it to end."
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            case.status = CaseStatus.SUBMITTED
            case.assigned_lawyer_id = None
            receipt = await db.get(CaseConsent, case.submission_consent_id)
            receipt.version = CONSENT_VERSION
            consent = {"caseId": str(case.id), "aiCaseAssessment": True}
            receipt.acknowledgements = consent
            job = await db.scalar(select(TriageJob).where(TriageJob.case_id == case.id))
            job.snapshot = {"consent_id": str(receipt.id), "report_text": {"testimony:test": story}}
            record = await db.get(CaseAssessment, self.record.id)
            record.result = {**record.result, "summary": [
                {"text": "Reported story: " + story}, {"text": "Long generated text " * 30},
                {"text": brief}, {"text": extra},
            ]}
            await db.commit()

        org = await self.client.get("/review/organisation/dashboard", headers=self.auth(self.staff))
        self.assertEqual(org.status_code, 200, org.text)
        row, = org.json()["awaiting_cases"]
        self.assertEqual(row["case_snapshot"], brief)
        self.assertNotIn("summary", row)
        staff_case = await self.client.get(f"/review/organisation/cases/{self.case_id}", headers=self.auth(self.staff))
        self.assertEqual(staff_case.status_code, 200, staff_case.text)
        self.assertEqual(staff_case.json()["summary"], f"{brief} {extra}")
        self.assertNotIn(story, staff_case.text)

        owner_path = f"/cases/{self.case_id}/survivor-workspace"
        owner = await self.client.get(owner_path, headers=self.auth(self.owner))
        self.assertEqual(owner.status_code, 200, owner.text)
        self.assertEqual(owner.json()["case_snapshot"], brief)
        self.assertNotIn("summary", owner.json())
        self.assertNotIn(extra, owner.text)
        self.assertEqual((await self.client.get(owner_path, headers=self.auth(self.other))).status_code, 404)

        lawyer_path = f"/review/legal/cases/{self.case_id}"
        self.assertEqual((await self.client.get(lawyer_path, headers=self.auth(self.lawyer))).status_code, 404)
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            case.status = CaseStatus.LAWYER_ASSIGNED
            case.assigned_lawyer_id = self.lawyer.id
            await db.commit()
        lawyer = await self.client.get(lawyer_path, headers=self.auth(self.lawyer))
        self.assertEqual(lawyer.status_code, 200, lawyer.text)
        self.assertEqual(lawyer.json()["case"]["case_snapshot"], brief)

        async with self.sessions() as db:
            receipt = await db.get(CaseConsent, case.submission_consent_id)
            receipt.acknowledgements = {**consent, "aiCaseAssessment": False}
            await db.commit()
        owner = await self.client.get(owner_path, headers=self.auth(self.owner))
        self.assertEqual(owner.json()["summary_status"], "human_review_only")
        self.assertIsNone(owner.json()["case_snapshot"])

    async def test_list_detail_dashboard_and_review_all_follow_current_assignment(self):
        path=f'/review/legal/cases/{self.case_id}'
        for user in [self.owner,self.staff]:
            self.assertEqual((await self.client.get('/review/legal/cases',headers=self.auth(user))).status_code,403)
        response=await self.client.get('/review/legal/cases',headers=self.auth(self.lawyer))
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['total'],1)
        detail=await self.client.get(path,headers=self.auth(self.lawyer))
        self.assertEqual(detail.status_code,200,detail.text)
        payload={'case_hash_key':detail.json()['case_hash_key'],'assignment_revision':detail.json()['assignment_revision']}
        review=await self.client.post(path+'/assignment-review',headers=self.auth(self.lawyer),json=payload)
        self.assertEqual(review.status_code,200,review.text)
        self.assertTrue((await self.client.get(path,headers=self.auth(self.lawyer))).json()['assignment_reviewed'])
        dashboard=await self.client.get('/review/legal/dashboard',headers=self.auth(self.lawyer))
        self.assertEqual(dashboard.status_code,200,dashboard.text)
        self.assertEqual(dashboard.json()['active'],1)
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.assigned_lawyer_id=None;await db.commit()
        self.assertEqual((await self.client.get('/review/legal/cases',headers=self.auth(self.lawyer))).json()['total'],0)
        self.assertEqual((await self.client.get('/review/legal/dashboard',headers=self.auth(self.lawyer))).json()['active'],0)
        self.assertEqual((await self.client.get(path,headers=self.auth(self.lawyer))).status_code,404)
        self.assertEqual((await self.client.post(path+'/assignment-review',headers=self.auth(self.lawyer),json=payload)).status_code,404)
        self.assertEqual((await self.client.get(self.base+'/documents',headers=self.auth(self.lawyer))).status_code,404)

    async def test_other_lawyers_and_organizations_never_see_ids_or_direct_links(self):
        async with self.sessions() as db:
            another=User(email='another-lawyer@example.com',role='lawyer')
            outsider=User(email='outside-lawyer@example.com',role='lawyer',organization_key='other')
            db.add_all([another,outsider]);await db.commit()
        for user in [another,outsider]:
            response=await self.client.get('/review/legal/cases',headers=self.auth(user))
            self.assertEqual(response.json()['items'],[])
            self.assertEqual((await self.client.get(f'/review/legal/cases/{self.case_id}',headers=self.auth(user))).status_code,404)
            self.assertEqual((await self.client.get(self.base+'/assessment',headers=self.auth(user))).status_code,404)

    async def test_withdrawn_sharing_removes_case_from_all_lists_and_documents(self):
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.lawyer_sharing_allowed=False;await db.commit()
        for path in ['/review/cases','/review/legal/cases']:
            response=await self.client.get(path,headers=self.auth(self.lawyer))
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json() if path=='/review/cases' else response.json()['items'],[])
        self.assertEqual((await self.client.get(f'/review/legal/cases/{self.case_id}',headers=self.auth(self.lawyer))).status_code,404)
        self.assertEqual((await self.client.get('/review/legal/dashboard',headers=self.auth(self.lawyer))).json()['pending_review'],0)

    async def test_reviews_are_invalidated_by_reassignment_and_case_content_changes(self):
        path=f'/review/legal/cases/{self.case_id}'
        payload={'case_hash_key':'','assignment_revision':None}
        self.assertEqual((await self.client.post(path+'/assignment-review',headers=self.auth(self.lawyer),json=payload)).status_code,200)
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.case_hash='new-content';case.assignment_revision=str(uuid4());await db.commit()
        self.assertFalse((await self.client.get(path,headers=self.auth(self.lawyer))).json()['assignment_reviewed'])
        self.assertEqual((await self.client.post(path+'/assignment-review',headers=self.auth(self.lawyer),json=payload)).status_code,409)

    async def test_counts_and_filters_ignore_other_assignments_and_closed_priority(self):
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.priority='High'
            db.add(Case(case_no='UNASSIGNED',status=CaseStatus.SUBMITTED,user_id=self.owner.id,priority='High'))
            db.add(Case(case_no='CLOSED',status=CaseStatus.CLOSED,user_id=self.owner.id,priority='High',assigned_lawyer_id=self.lawyer.id,lawyer_sharing_allowed=True))
            await db.commit()
        response=await self.client.get('/review/legal/cases?filter=high-priority&limit=1',headers=self.auth(self.lawyer))
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['total'],1)
        self.assertEqual(response.json()['counts']['all'],2)
        self.assertEqual(response.json()['active_count'],1)
        self.assertNotIn('UNASSIGNED',response.text)

    async def test_detail_summary_and_activity_are_scoped_and_stale_context_hides_draft(self):
        path=f'/review/legal/cases/{self.case_id}'
        detail=(await self.client.get(path,headers=self.auth(self.lawyer))).json()
        self.assertEqual(detail['case']['id'],str(self.case_id))
        await self.client.post(path+'/assignment-review',headers=self.auth(self.lawyer),json={'case_hash_key':'','assignment_revision':None})
        dashboard=(await self.client.get('/review/legal/dashboard',headers=self.auth(self.lawyer))).json()
        self.assertTrue(any('assignment reviewed' in item['description'].lower() for item in dashboard['activities']))
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.assessment_context={'jurisdictions':['CHANGED'],'jurisdiction_status':'confirmed'};await db.commit()
        page=(await self.client.get('/review/legal/cases',headers=self.auth(self.lawyer))).json()
        self.assertFalse(page['items'][0]['draft_ready'])
        detail=(await self.client.get(path,headers=self.auth(self.lawyer))).json()
        self.assertIsNone(detail['assessment']['assessment'])

    async def test_latest_document_review_is_consistent_between_list_and_detail(self):
        from cases.models.triage import PreparationReview
        async with self.sessions() as db:
            db.add(PreparationReview(reviewer_label='Fictional reviewer',document_text='Fictional summary',assessment_id=self.record.id,reviewer_id=self.lawyer.id,document_type='case_summary',decision='reviewed',notes='Fictional review'))
            await db.commit()
        page=(await self.client.get('/review/legal/cases',headers=self.auth(self.lawyer))).json()
        self.assertTrue(page['items'][0]['triage_reviewed'])
        async with self.sessions() as db:
            db.add(PreparationReview(reviewer_label='Fictional reviewer',document_text='Fictional summary',assessment_id=self.record.id,reviewer_id=self.staff.id,document_type='case_summary',decision='changes_requested',notes='Fictional changes'))
            await db.commit()
        page=(await self.client.get('/review/legal/cases',headers=self.auth(self.lawyer))).json()
        detail=(await self.client.get(f'/review/legal/cases/{self.case_id}',headers=self.auth(self.lawyer))).json()
        self.assertFalse(page['items'][0]['triage_reviewed'])
        self.assertFalse(detail['case']['triage_reviewed'])

    async def test_dashboard_full_totals_bounded_previews_and_no_cross_assignment_leak(self):
        from system.models.audit import AuditLog
        from system.services.audit import log_audit_event
        from system.models.audit import AuditAction
        async with self.sessions() as db:
            for i in range(12):
                db.add(Case(case_no=f'VISIBLE-{i}', status=CaseStatus.LAWYER_ASSIGNED, user_id=self.owner.id,
                    assigned_lawyer_id=self.lawyer.id, lawyer_sharing_allowed=True, priority='High'))
            hidden = Case(case_no='PRIVATE-OTHER', status=CaseStatus.LAWYER_ASSIGNED, user_id=self.owner.id,
                assigned_lawyer_id=self.staff.id, lawyer_sharing_allowed=True, priority='High')
            db.add(hidden); await db.flush()
            await log_audit_event(db, action=AuditAction.UPDATE, resource_type='case', resource_id=hidden.id,
                actor_id=self.staff.id, description='Case intake secret must not leak')
            await db.commit()
        response = await self.client.get('/review/legal/dashboard', headers=self.auth(self.lawyer))
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(response.headers['cache-control'], 'private, no-store')
        self.assertEqual(data['active'], 13)
        self.assertEqual(data['high_priority'], 12)
        self.assertEqual(data['attention_total'], 13)
        self.assertEqual(len(data['attention']), 10)
        self.assertNotIn('PRIVATE-OTHER', response.text)
        self.assertNotIn('secret', response.text)
        self.assertTrue(data['generated_at'])
        for user in [self.owner, self.staff, self.other]:
            self.assertEqual((await self.client.get('/review/legal/dashboard', headers=self.auth(user))).status_code, 403)

    async def test_dashboard_high_priority_remains_visible_after_reviews_and_sharing_revokes_everything(self):
        from cases.models.triage import PreparationReview
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id); case.priority = 'High'
            db.add(LawyerAssignmentReview(case_id=case.id, reviewer_id=self.lawyer.id, case_hash_key='', assignment_revision=None))
            for kind in ['case_summary', 'affidavit']:
                db.add(PreparationReview(reviewer_label='Fictional lawyer', document_text='Fictional draft',
                    assessment_id=self.record.id, reviewer_id=self.lawyer.id, document_type=kind, decision='reviewed', notes=''))
            await db.commit()
        response = await self.client.get('/review/legal/dashboard', headers=self.auth(self.lawyer))
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data['pending_review'], 0)
        self.assertEqual(data['assessments_pending'], 0)
        self.assertEqual(data['drafts_pending'], 0)
        self.assertEqual(data['attention_total'], 1)
        self.assertEqual(data['attention'][0]['id'], str(self.case_id))
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id); case.lawyer_sharing_allowed = False; await db.commit()
        data = (await self.client.get('/review/legal/dashboard', headers=self.auth(self.lawyer))).json()
        for key in ['active', 'high_priority', 'pending_review', 'evidence_pending', 'drafts_pending', 'assessments_pending', 'unread_messages', 'attention_total']:
            self.assertEqual(data[key], 0, key)
        self.assertEqual(data['attention'], [])
        self.assertEqual(data['activities'], [])

    async def test_dashboard_unread_counts_follow_current_thread_and_read_receipts(self):
        from messaging.models.conversation import Conversation, ConversationParticipant
        from messaging.models.message import Message
        from triage.queue import utcnow
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id); case.assignment_revision = 'new-revision'
            current = Conversation(case_id=case.id, case_thread_key=f'{case.id}:{self.lawyer.id}:new-revision')
            stale = Conversation(case_id=case.id, case_thread_key=f'{case.id}:{self.lawyer.id}:old-revision')
            db.add_all([current, stale]); await db.flush()
            participant = ConversationParticipant(conversation_id=current.id, user_id=self.lawyer.id)
            db.add_all([participant, ConversationParticipant(conversation_id=stale.id, user_id=self.lawyer.id)])
            for thread in [current, stale]:
                db.add(Message(conversation_id=thread.id, sender_id=self.owner.id, receiver_id=self.lawyer.id, content='Fictional survivor reply'))
            db.add(Message(conversation_id=current.id, sender_id=self.lawyer.id, receiver_id=self.owner.id, content='Fictional lawyer reply'))
            await db.commit(); participant_id = participant.id
        data = (await self.client.get('/review/legal/dashboard', headers=self.auth(self.lawyer))).json()
        self.assertEqual(data['unread_messages'], 1)
        self.assertTrue(data['attention'][0]['has_unread'])
        async with self.sessions() as db:
            participant = await db.get(ConversationParticipant, participant_id); participant.last_read_at = utcnow(); await db.commit()
        data = (await self.client.get('/review/legal/dashboard', headers=self.auth(self.lawyer))).json()
        self.assertEqual(data['unread_messages'], 0)
        self.assertFalse(data['attention'][0]['has_unread'])
