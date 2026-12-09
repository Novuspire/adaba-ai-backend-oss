import unittest
from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from tests.test_case_email import CaseEmailTests
from mailer.checkins import schedule_checkins
from mailer.models.delivery import EmailDelivery
from cases.models.cases import Case
from workspace.models.preferences import WorkspacePreference
from mailer.service import drain

class CheckinTests(CaseEmailTests):
    async def prepare(self):
        self.at=datetime(2026,11,15,tzinfo=timezone.utc)
        async with self.sessions() as db:
            case=await db.get(Case,self.case.id)
            case.status='submitted';case.assigned_lawyer_id=None
            case.submitted_at=self.at-timedelta(hours=72)
            await db.commit()

    async def count(self):
        async with self.sessions() as db:
            return len((await db.scalars(select(EmailDelivery))).all())

    async def test_two_intervals_and_downtime_do_not_duplicate(self):
        await self.prepare()
        await schedule_checkins(self.sessions,self.at-timedelta(seconds=1),72)
        self.assertEqual(await self.count(),0)
        await schedule_checkins(self.sessions,self.at,72)
        await schedule_checkins(self.sessions,self.at,72)
        self.assertEqual(await self.count(),1)
        await schedule_checkins(self.sessions,self.at+timedelta(hours=72),72)
        self.assertEqual(await self.count(),2)
        await schedule_checkins(self.sessions,self.at+timedelta(days=30),72)
        self.assertEqual(await self.count(),3)

    async def test_assignment_before_delivery_suppresses(self):
        await self.prepare();await schedule_checkins(self.sessions,self.at,72)
        async with self.sessions() as db:
            case=await db.get(Case,self.case.id);case.assigned_lawyer_id=self.lawyer.id
            await db.commit()
        await drain(self.sessions)
        self.assertEqual(await self.status(),'suppressed')

    async def test_preferences_disabled_and_closed(self):
        await self.prepare()
        await schedule_checkins(self.sessions,self.at,0)
        self.assertEqual(await self.count(),0)
        async with self.sessions() as db:
            db.add(WorkspacePreference(user_id=self.survivor.id,notifications={'cases':False}));await db.commit()
        await schedule_checkins(self.sessions,self.at,72)
        self.assertEqual(await self.count(),0)
        async with self.sessions() as db:
            case=await db.get(Case,self.case.id);case.status='closed';await db.commit()
        await schedule_checkins(self.sessions,self.at,72)
        self.assertEqual(await self.count(),0)
