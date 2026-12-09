"""Check-in timestamps are claimed under the case lock, with the outbox transaction."""
from datetime import datetime, timezone, timedelta
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from cases.models.cases import Case
from workspace.models.preferences import WorkspacePreference
from mailer.service import enqueue

CHECKIN_TEXT = "Your report is with the organization. You’re still waiting for a lawyer. We’ll let you know here when one is assigned."

class CheckinSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', extra='ignore')
    unassigned_case_checkin_hours: int = Field(default=72, ge=0)

def eligible(case):
    return (case.status in ('submitted', 'under_review') and case.lawyer_sharing_allowed
            and case.assigned_lawyer_id is None and case.user_id is not None)

def aware(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value

async def schedule_checkins(session_factory, at=None, hours=None):
    at = at or datetime.now(timezone.utc)
    hours = CheckinSettings().unassigned_case_checkin_hours if hours is None else hours
    if hours <= 0:
        return
    cutoff = at - timedelta(hours=hours)
    async with session_factory() as db:
        cases = (await db.scalars(select(Case).where(
            Case.status.in_(['submitted', 'under_review']), Case.assigned_lawyer_id.is_(None),
            Case.lawyer_sharing_allowed.is_(True), Case.user_id.is_not(None),
            Case.submitted_at <= cutoff,
            (Case.last_checkin_at.is_(None) | (Case.last_checkin_at <= cutoff))
        ).with_for_update(skip_locked=True).limit(100))).all()
        for case in cases:
            pref = await db.scalar(select(WorkspacePreference).where(WorkspacePreference.user_id == case.user_id))
            if pref and pref.notifications.get('cases') is False:
                continue
            case.last_checkin_at = at
            await enqueue(db, case, case.user_id, 'waiting', f'waiting:{case.id}:{at.isoformat()}')
        await db.commit()
