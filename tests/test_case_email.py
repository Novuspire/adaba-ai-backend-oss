import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy import select
from includes.utils.database import Base, auto_discover_models
from includes.services.messaging.email.schemas import EmailResponse
from configs.email import EmailProvider
from mailer.service import enqueue, drain
from mailer.models.delivery import EmailDelivery
from cases.models.cases import Case
from users.models.users import User

class CaseEmailTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        auto_discover_models()
        self.engine=create_async_engine('sqlite+aiosqlite:///:memory:')
        async with self.engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
        self.sessions=async_sessionmaker(self.engine,expire_on_commit=False)
        async with self.sessions() as db:
            self.survivor=User(email='survivor@example.com', role='survivor')
            self.lawyer=User(email='lawyer@example.com',role='lawyer',first_name='Sample',last_name='Advisor')
            db.add_all([self.survivor,self.lawyer]);await db.flush()
            self.case=Case(user_id=self.survivor.id,case_no='TEST-EMAIL',status='lawyer_assigned',
                survivor_intake={'safe_to_contact':'yes','contact_channel':'email'},
                assigned_lawyer_id=self.lawyer.id,assignment_revision='one',lawyer_sharing_allowed=True)
            db.add(self.case);await db.commit()
        self.service=AsyncMock();self.service.send_simple.return_value=EmailResponse(success=True,provider='resend',message_id='receipt')
        self.patches=[patch('mailer.service.email_settings.case_notifications_enabled',True),
            patch('mailer.service.email_settings.provider',EmailProvider.RESEND),
            patch('mailer.service.get_email_service',return_value=self.service)]
        for p in self.patches:p.start()
    async def asyncTearDown(self):
        for p in self.patches:p.stop()
        await self.engine.dispose()
    async def queue(self,kind='assigned_survivor'):
        async with self.sessions() as db:
            case=await db.get(Case,self.case.id)
            await enqueue(db,case,self.survivor.id,kind,'unique-event');await db.commit()
    async def status(self):
        async with self.sessions() as db:return (await db.scalar(select(EmailDelivery))).status
    async def test_survivor_notice_is_neutral_and_contains_no_case_or_lawyer_details(self):
        await self.queue();await drain(self.sessions);await drain(self.sessions)
        self.assertEqual(self.service.send_simple.await_count,1)
        body=self.service.send_simple.call_args.kwargs
        self.assertEqual(body['to'],'survivor@example.com')
        self.assertNotIn('Sample Advisor',body['text']);self.assertNotIn(str(self.case.id),body['text'])
        self.assertNotIn('case',body['text']);self.assertIn('/survivor/dashboard',body['text'])
        self.assertEqual(await self.status(),'sent')

    async def test_current_safe_contact_preference_suppresses_already_queued_email(self):
        from cases.intake import SurvivorIntake
        for index, value in enumerate(({}, {'safe_to_contact':'no'}, {'safe_to_contact':'unsure'},
            {'safe_to_contact':'declined'}, {'safe_to_contact':'yes','contact_channel':'in_app'},
            {'safe_to_contact':'yes','contact_channel':'email','contact_window':'Weekdays after 10'},
            {'safe_to_contact':'yes','contact_channel':'email','confidentiality':'Please arrange contact first'})):
            async with self.sessions() as db:
                case=await db.get(Case,self.case.id)
                await enqueue(db,case,self.survivor.id,'submitted',f'contact-{index}')
                case.survivor_intake=SurvivorIntake(**value).model_dump();await db.commit()
            await drain(self.sessions)
        self.service.send_simple.assert_not_called()
        async with self.sessions() as db:
            self.assertTrue(all(job.status=='suppressed' for job in (await db.scalars(select(EmailDelivery))).all()))

    async def test_staff_assignment_notice_is_not_suppressed_by_survivor_preferences(self):
        async with self.sessions() as db:
            case=await db.get(Case,self.case.id);case.survivor_intake={'safe_to_contact':'no'}
            await enqueue(db,case,self.lawyer.id,'assigned_lawyer','lawyer-event');await db.commit()
        await drain(self.sessions)
        self.assertEqual(self.service.send_simple.await_count,1)
        self.assertEqual(self.service.send_simple.call_args.kwargs['to'],'lawyer@example.com')

    async def test_incoming_staff_notice_explains_what_happened_and_links_to_the_report(self):
        async with self.sessions() as db:
            staff = User(email='staff@example.com', role='organisation')
            other_staff = User(email='other@example.com', role='organisation', organization_key='elsewhere')
            db.add_all([staff, other_staff]); await db.flush()
            case = await db.get(Case, self.case.id)
            case.status = 'submitted'
            case.submitted_at = datetime(2026, 10, 12, 12, 30, tzinfo=timezone.utc)
            case.survivor_alias = 'Private survivor alias'
            case.survivor_intake = {'safe_to_contact': 'no', 'safety_details': 'Private intake details'}
            await enqueue(db, case, staff.id, 'incoming', 'incoming-staff')
            await enqueue(db, case, other_staff.id, 'incoming', 'incoming-other')
            await db.commit()
        await drain(self.sessions)
        self.assertEqual(self.service.send_simple.await_count, 1)
        message = self.service.send_simple.call_args.kwargs
        self.assertEqual(message['to'], 'staff@example.com')
        self.assertEqual(message['subject'], 'Justice Intake - New abuse report for review')
        for part in (message['text'], message['html']):
            self.assertIn('A survivor submitted an abuse report.', part)
            self.assertIn('Review abuse report', part)
            self.assertIn(self.case.case_no, part)
            self.assertIn('12 Oct 2026, 1:30 PM WAT', part)
            self.assertIn(f'/organisation/cases?case={self.case.id}', part)
            for private in (self.survivor.email, 'Private survivor alias', 'Private intake details'):
                self.assertNotIn(private, part)

    async def test_reassignment_suppresses_stale_notice(self):
        await self.queue()
        async with self.sessions() as db:
            case=await db.get(Case,self.case.id);case.assignment_revision='two';await db.commit()
        await drain(self.sessions);self.service.send_simple.assert_not_called()
        self.assertEqual(await self.status(),'suppressed')
    async def test_timeout_is_not_repeated(self):
        await self.queue();self.service.send_simple.side_effect=TimeoutError()
        await drain(self.sessions);await drain(self.sessions)
        self.assertEqual(self.service.send_simple.await_count,1)
        self.assertEqual(await self.status(),'unconfirmed')

    async def test_notification_preferences_are_respected(self):
        from workspace.models.preferences import WorkspacePreference
        await self.queue()
        async with self.sessions() as db:
            db.add(WorkspacePreference(user_id=self.survivor.id,notifications={'cases':False}));await db.commit()
        await drain(self.sessions)
        self.service.send_simple.assert_not_called()
        self.assertEqual(await self.status(),'suppressed')

    async def test_feedback_email_has_link_but_no_feedback_body(self):
        from feedback.models.tickets import FeedbackTicket
        from mailer.service import enqueue_feedback
        async with self.sessions() as db:
            ticket=FeedbackTicket(reporter_id=self.survivor.id, organization_key='default',dashboard='survivor',
                category='other',title='Private test title',description='PRIVATE FEEDBACK BODY',request_digest='test')
            db.add(ticket);await db.flush()
            await enqueue_feedback(db,ticket,'feedback-test');await db.commit()
        await drain(self.sessions)
        body=self.service.send_simple.call_args.kwargs
        self.assertIn('/survivor/feedback?ticket=',body['text'])
        self.assertNotIn('PRIVATE',body['text']);self.assertNotIn('Private test title',body['text'])

    async def test_pending_messages_are_grouped_per_case_and_recipient(self):
        from uuid import uuid4
        first,second=uuid4(),uuid4()
        async with self.sessions() as db:
            case=await db.get(Case,self.case.id)
            await enqueue(db,case,self.survivor.id,'message','message-one',message_id=first)
            await db.flush()
            await enqueue(db,case,self.survivor.id,'message','message-two',message_id=second)
            await db.commit()
            jobs=(await db.scalars(select(EmailDelivery))).all()
            self.assertEqual(len(jobs),1)
            self.assertEqual(jobs[0].message_id,second)

    async def test_rolled_back_case_action_does_not_send_email(self):
        async with self.sessions() as db:
            case=await db.get(Case,self.case.id)
            await enqueue(db,case,self.survivor.id,'submitted','rolled-back')
            await db.rollback()
        await drain(self.sessions)
        self.service.send_simple.assert_not_called()

    async def test_urgent_notice_rechecks_staff_scope_and_contains_no_survivor_details(self):
        async with self.sessions() as db:
            staff=User(email='staff@example.com',role='organisation');db.add(staff);await db.flush()
            case=await db.get(Case,self.case.id);case.survivor_intake={'immediate_concern':'yes','safety_details':'PRIVATE DETAILS'}
            case.submitted_at = datetime(2026, 10, 11, 23, 30, tzinfo=timezone.utc)
            await enqueue(db,case,staff.id,'urgent_safety','urgent-staff');await db.commit()
        await drain(self.sessions)
        body=self.service.send_simple.call_args.kwargs
        self.assertEqual(body['to'],'staff@example.com')
        self.assertEqual(body['subject'], 'Justice Intake - Urgent safety concern on an abuse report')
        for part in (body['text'], body['html']):
            self.assertIn('urgent safety concern', part)
            self.assertIn('Review safety concern', part)
            self.assertIn('safe-contact preferences', part)
            self.assertIn('12 Oct 2026, 12:30 AM WAT', part)
            self.assertNotIn('PRIVATE', part)
        self.service.send_simple.reset_mock()
        async with self.sessions() as db:
            case=await db.get(Case,self.case.id)
            await enqueue(db,case,self.lawyer.id,'urgent_safety','urgent-lawyer')
            lawyer=await db.get(User,self.lawyer.id);lawyer.organization_key='elsewhere';await db.commit()
        await drain(self.sessions);self.service.send_simple.assert_not_called()
