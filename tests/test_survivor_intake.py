import importlib.util
import json
from pathlib import Path
from uuid import uuid4
import unittest
from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa
from sqlalchemy import select
import test_preparation_documents as fixtures
from cases.models.cases import Case
from cases.intake import SurvivorIntake
from system.models.audit import AuditLog
from users.models.users import User


class SurvivorIntakeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown = fixtures.PreparationDocumentTests.asyncTearDown
    auth = fixtures.PreparationDocumentTests.auth

    async def test_owner_edit_staff_read_and_assignment_boundaries(self):
        own = f'/cases/{self.case_id}/survivor-intake'
        review = f'/review/cases/{self.case_id}/survivor-intake'
        initial = await self.client.get(own, headers=self.auth(self.owner))
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.json()['intake']['safe_to_contact'], 'not_asked')
        self.assertEqual(initial.headers['cache-control'], 'private, no-store')
        value = SurvivorIntake(safe_to_contact='no', immediate_concern='yes', preferred_name='Fictional initials',
            safety_details='PRIVATE SAFETY', desired_outcome='PRIVATE OUTCOME').model_dump()
        saved = await self.client.put(own, headers=self.auth(self.owner), json={'expected_version': 0, 'intake': value})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['version'], 1)
        self.assertTrue(saved.json()['safety_review_requested'])
        for actor in (self.staff, self.lawyer):
            read = await self.client.get(review, headers=self.auth(actor))
            self.assertEqual(read.status_code, 200, read.text)
            self.assertFalse(read.json()['can_edit'])
            self.assertEqual(read.json()['intake'], {**value, 'preferred_name': ''})
            self.assertEqual((await self.client.put(own, headers=self.auth(actor), json={'expected_version': 1, 'intake': value})).status_code, 404)
        self.assertEqual((await self.client.get(review, headers=self.auth(self.other))).status_code, 404)
        self.assertEqual((await self.client.get(review, headers=self.auth(self.owner))).status_code, 404)
        self.assertEqual((await self.client.get(own, headers=self.auth(self.other))).status_code, 404)
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id)
            self.assertEqual(case.priority, 'High'); self.assertFalse(case.action_needed)
            self.assertIsNone(case.survivor_alias)
            self.assertEqual(saved.json()['intake']['preferred_name'], '')
            case.lawyer_sharing_allowed = False
            logs = (await db.scalars(select(AuditLog).where(AuditLog.resource_type == 'case'))).all()
            self.assertNotIn('PRIVATE SAFETY', str([log.details for log in logs]))
            await db.commit()
        self.assertEqual((await self.client.get(review, headers=self.auth(self.lawyer))).status_code, 404)

    async def test_version_validation_closed_and_draft_privacy(self):
        own = f'/cases/{self.case_id}/survivor-intake'
        payload = {'expected_version': 0, 'intake': {'safe_to_contact': 'declined'}}
        self.assertEqual((await self.client.put(own, headers=self.auth(self.owner), json=payload)).status_code, 200)
        self.assertEqual((await self.client.put(own, headers=self.auth(self.owner), json=payload)).status_code, 409)
        for invalid in ({'safe_to_contact': True}, {'immediate_concern': 'low'}, {'impact': 'x'*1501}, {'contact_window':'bad\0text'}, {'user_id':str(self.owner.id)}):
            self.assertEqual((await self.client.put(own, headers=self.auth(self.owner), json={'expected_version':1,'intake':invalid})).status_code, 422)
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id); case.status = 'draft'; await db.commit()
        review = f'/review/cases/{self.case_id}/survivor-intake'
        self.assertEqual((await self.client.get(review, headers=self.auth(self.staff))).status_code, 404)
        async with self.sessions() as db:
            case = await db.get(Case, self.case_id); case.status = 'closed'; await db.commit()
        self.assertFalse((await self.client.get(own, headers=self.auth(self.owner))).json()['can_edit'])
        self.assertEqual((await self.client.put(own, headers=self.auth(self.owner), json={'expected_version':1,'intake':{}})).status_code,409)

    async def test_atomic_draft_save_legacy_preservation_and_model_exclusion(self):
        from cases.reports import ReportDraftInput, save_report_record, load_report
        from configs.triage import TriageSettings
        from triage.queue import enqueue_submission
        case_id = uuid4()
        value = {'safe_to_contact':'yes','contact_channel':'email','contact_window':'PRIVATE CONTACT TIME','harm_location':'PRIVATE LOCATION','impact':'PRIVATE IMPACT'}
        data = dict(testimony='[FICTIONAL TEST] A fictional report.', share_with_lawyer=True, intake_context=value, expected_intake_version=0)
        async with self.sessions() as db:
            user = await db.get(User,self.owner.id)
            case = await save_report_record(case_id,ReportDraftInput(**data),db,user)
            await db.commit()
            self.assertEqual(case.intake_version,1)
            await save_report_record(case_id,ReportDraftInput(testimony='[FICTIONAL TEST] Updated fictional story.',share_with_lawyer=True),db,user)
            await db.commit()
            self.assertEqual(case.survivor_intake['contact_window'],'PRIVATE CONTACT TIME')
            case = await load_report(db,case_id)
            from cases.consent import CONSENT_VERSION, ConsentAcceptance, accept_consent
            receipt = await accept_consent(ConsentAcceptance(version=CONSENT_VERSION, caseId=case_id,
                encryptedStorage=True, legalSupportSharing=True, editBeforeSubmission=True, aiCaseAssessment=True), db, user)
            case.status = 'submitted'
            case.submission_consent_id = receipt.id
            settings = TriageSettings(enabled=True,organization_key='default',library_id='fictional',library_version='1',
                cfa_api_key='fictional-test-key',cfa_private_knowledge_base_id='fictional-private')
            job=await enqueue_submission(db,case,settings)
            self.assertIsNotNone(job)
            self.assertNotIn('PRIVATE',json.dumps(job.snapshot))
            # Preferences are not smuggled into general case payloads or legal drafts.
            from cases.schemas import CaseResponse
            self.assertNotIn('survivor_intake',CaseResponse.model_fields)
            self.assertNotIn('PRIVATE',json.dumps(self.record.result))

    async def test_intake_change_marks_saved_framework_stale(self):
        from test_assessment_framework import inputs
        path=f'/review/cases/{self.case_id}/framework-assessment'
        first=(await self.client.get(path,headers=self.auth(self.staff))).json()
        saved=await self.client.post(path,headers=self.auth(self.staff),json={**inputs(0),'request_id':str(uuid4()),'expected_version':0,'expected_snapshot':first['snapshot_digest']})
        self.assertEqual(saved.status_code,200,saved.text)
        await self.client.put(f'/cases/{self.case_id}/survivor-intake',headers=self.auth(self.owner),json={'expected_version':0,'intake':{'impact':'A fictional reported impact'}})
        self.assertTrue((await self.client.get(path,headers=self.auth(self.staff))).json()['review']['stale'])

    async def test_urgent_alerts_notify_current_reviewers_without_exposing_private_answers(self):
        from mailer.models.delivery import EmailDelivery
        from workspace.models.preferences import WorkspacePreference
        from cases.intake import SurvivorIntake
        own=f'/cases/{self.case_id}/survivor-intake'
        async with self.sessions() as db:
            db.add(WorkspacePreference(user_id=self.staff.id,notifications={'cases':False,'messages':False,'feedback':False}));await db.commit()
        value=SurvivorIntake(immediate_concern='yes',safety_details='PRIVATE SAFETY DETAILS').model_dump()
        saved=await self.client.put(own,headers=self.auth(self.owner),json={'expected_version':0,'intake':value})
        self.assertEqual(saved.status_code,200,saved.text)
        async with self.sessions() as db:
            queued=(await db.scalars(select(EmailDelivery).where(EmailDelivery.kind=='urgent_safety'))).all()
            self.assertEqual({job.recipient_id for job in queued},{self.staff.id,self.lawyer.id})
        path='/workspace/notifications?dashboard=organisation'
        page=await self.client.get(path,headers=self.auth(self.staff))
        self.assertEqual(page.status_code,200,page.text)
        alerts=[item for item in page.json()['items'] if item['category']=='safety']
        self.assertEqual(len(alerts),1);self.assertFalse(alerts[0]['read'])
        self.assertIn(str(self.case_id),alerts[0]['href']);self.assertNotIn('PRIVATE',json.dumps(alerts))
        lawyer=await self.client.get('/workspace/notifications?dashboard=lawyer',headers=self.auth(self.lawyer))
        self.assertTrue(any(item['category']=='safety' for item in lawyer.json()['items']))
        unrelated=await self.client.get(path,headers=self.auth(self.other))
        self.assertFalse(any(item['category']=='safety' for item in unrelated.json()['items']))
        marked=await self.client.post('/workspace/notifications/read?dashboard=organisation',headers=self.auth(self.staff),json={'ids':[alerts[0]['id']]})
        self.assertTrue(next(item for item in marked.json()['items'] if item['id']==alerts[0]['id'])['read'])
        value['contact_window']='Contact instructions changed, not the concern'
        await self.client.put(own,headers=self.auth(self.owner),json={'expected_version':1,'intake':value})
        async with self.sessions() as db:
            self.assertEqual(len((await db.scalars(select(EmailDelivery).where(EmailDelivery.kind=='urgent_safety'))).all()),2)
            case=await db.get(Case,self.case_id);case.assigned_lawyer_id=None;await db.commit()
        former=await self.client.get('/workspace/notifications?dashboard=lawyer',headers=self.auth(self.lawyer))
        self.assertFalse(any(item['category']=='safety' for item in former.json()['items']))

    async def test_draft_urgent_concern_is_private_until_submission(self):
        from cases.intake import notify_urgent_intake
        from mailer.models.delivery import EmailDelivery
        async with self.sessions() as db:
            case=await db.get(Case,self.case_id);case.status='draft';case.survivor_intake={'immediate_concern':'yes'}
            await notify_urgent_intake(db,case,self.owner);await db.commit()
            self.assertFalse((await db.scalars(select(EmailDelivery))).all())
        page=await self.client.get('/workspace/notifications?dashboard=organisation',headers=self.auth(self.staff))
        self.assertFalse(any(item['category']=='safety' for item in page.json()['items']))
        result=await self.client.post(f'/cases/{self.case_id}/submit',headers=self.auth(self.owner))
        self.assertEqual(result.status_code,200,result.text)
        page=await self.client.get('/workspace/notifications?dashboard=organisation',headers=self.auth(self.staff))
        self.assertTrue(any(item['category']=='safety' for item in page.json()['items']))


class IntakeMigrationTests(unittest.TestCase):
    def test_upgrade_backfills_existing_case_and_downgrade_preserves_it(self):
        path=Path(__file__).parents[1]/'migrations/versions/z6d123_survivor_intake.py'
        spec=importlib.util.spec_from_file_location('intake_migration',path)
        migration=importlib.util.module_from_spec(spec);spec.loader.exec_module(migration)
        engine=sa.create_engine('sqlite:///:memory:')
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE "case" (id TEXT PRIMARY KEY)')
            conn.exec_driver_sql("INSERT INTO \"case\" VALUES ('existing')")
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                self.assertEqual(conn.exec_driver_sql('SELECT survivor_intake, intake_version FROM "case"').one(),('{}',0))
                migration.downgrade()
                self.assertEqual(conn.exec_driver_sql('SELECT id FROM "case"').scalar_one(),'existing')
        engine.dispose()
