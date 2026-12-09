"""Private survivor preferences, kept outside model inputs and legal documents."""
from typing import Annotated, Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from cases.models.cases import Case
from cases.review import review_case
from includes.utils.database import get_db
from system.models.audit import AuditAction
from system.services.audit import log_audit_event
from users.dependencies import get_current_user
from users.models.users import User

Answer = Literal['not_asked', 'yes', 'no', 'unsure', 'declined']
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500, pattern=r'^[^\x00]*$')]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1500, pattern=r'^[^\x00]*$')]


class SurvivorIntake(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    safe_to_contact: Answer = 'not_asked'
    contact_channel: Literal['in_app', 'email'] = 'in_app'
    contact_window: ShortText = ''
    immediate_concern: Answer = 'not_asked'
    safety_details: LongText = ''
    preferred_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120, pattern=r'^[^\x00]*$')] = ''
    confidentiality: ShortText = ''
    harm_location: ShortText = ''
    impact: LongText = ''
    desired_outcome: LongText = ''
    support_requested: Answer = 'not_asked'
    support_details: ShortText = ''


class IntakeUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    expected_version: int = Field(ge=0)
    intake: SurvivorIntake


class IntakeReceipt(BaseModel):
    intake: SurvivorIntake
    version: int
    can_edit: bool
    safety_review_requested: bool


def present(case, *, owner=False):
    intake = SurvivorIntake.model_validate(case.survivor_intake or {})
    return IntakeReceipt(intake=intake, version=case.intake_version or 0,
        can_edit=owner and case.status != 'closed',
        safety_review_requested=intake.immediate_concern == 'yes')


def apply_intake(case, intake, expected_version):
    if expected_version != (case.intake_version or 0):
        raise HTTPException(409, 'Your preferences changed in another window. Reload before saving.')
    previous = SurvivorIntake.model_validate(case.survivor_intake or {}).model_dump(mode='json')
    value = intake.model_dump(mode='json')
    # Keep historical names readable. Report preferences cannot choose a new alias.
    value['preferred_name'] = previous['preferred_name']
    if value == previous:
        return False
    case.survivor_intake = value
    case.intake_version = (case.intake_version or 0) + 1
    if intake.immediate_concern == 'yes':
        # A survivor's explicit urgent disclosure requests human review; no risk score is inferred.
        case.priority = 'High'
    return True


def case_email_allowed(case):
    """Unknown/no/in-app-only or time-limited preferences suppress external case email."""
    intake = SurvivorIntake.model_validate(case.survivor_intake or {})
    return (intake.safe_to_contact == 'yes' and intake.contact_channel == 'email'
        and not intake.contact_window and not intake.confidentiality)


async def notify_urgent_intake(db, case, actor):
    """Transactional staff alert; drafts never disclose preferences or trigger contact."""
    if case.status in ('draft', 'closed') or SurvivorIntake.model_validate(case.survivor_intake or {}).immediate_concern != 'yes':
        return False
    await log_audit_event(db, action=AuditAction.UPDATE, resource_type='case', resource_id=case.id,
        actor_id=actor.id, actor_email=actor.email, description='Urgent safety review requested',
        details={'intake_version': case.intake_version})
    from mailer.service import enqueue
    staff = (await db.scalars(select(User).where(User.role == 'organisation', User.organization_key == case.organization_key))).all()
    recipients = {member.id for member in staff}
    if case.assigned_lawyer_id and case.lawyer_sharing_allowed:
        recipients.add(case.assigned_lawyer_id)
    for recipient in recipients:
        await enqueue(db, case, recipient, 'urgent_safety', f'urgent:{case.id}:{case.intake_version}:{recipient}')
    return bool(recipients)


async def owned_case(db, user, case_id):
    case = await db.scalar(select(Case).where(Case.id == case_id, Case.user_id == user.id).with_for_update())
    if case is None:
        raise HTTPException(404, 'Case was not found.')
    return case


router = APIRouter(tags=['Survivor intake preferences'])


@router.get('/cases/{case_id}/survivor-intake', response_model=IntakeReceipt,
    summary='Read your private case intake and safe-contact preferences')
async def read_own_intake(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    return present(await owned_case(db, user, case_id), owner=True)


@router.put('/cases/{case_id}/survivor-intake', response_model=IntakeReceipt,
    summary='Update your optional intake and safe-contact preferences',
    description='Owner-only, version-checked replacement; available after submission until closure. '
        'Unknown and declined answers remain distinct. An explicit urgent concern raises case priority for human review; '
        'on submitted reports it creates a staff/assigned-lawyer in-app alert and queues email notices. Drafts stay private. '
        'It does not contact emergency services or calculate a risk rating. External case emails require explicit email '
        'permission and no contact-time restriction or unreviewed contact/confidentiality instructions, rechecked at delivery. Account-security emails are unaffected. '
        'Preferences are not included in model inputs or generated documents.')
async def update_own_intake(case_id: UUID, payload: IntakeUpdate, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await owned_case(db, user, case_id)
    if case.status == 'closed':
        raise HTTPException(409, 'Closed case preferences are read-only.')
    previous = SurvivorIntake.model_validate(case.survivor_intake or {})
    changed = apply_intake(case, payload.intake, payload.expected_version)
    needs_wake = False
    if changed:
        await log_audit_event(db, action=AuditAction.UPDATE, resource_type='case', resource_id=case.id,
            actor_id=user.id, actor_email=user.email, description='Survivor intake preferences updated',
            details={'intake_version': case.intake_version})
        if payload.intake.immediate_concern == 'yes' and (previous.immediate_concern != 'yes' or previous.safety_details != payload.intake.safety_details):
            needs_wake = await notify_urgent_intake(db, case, user)
    await db.commit()
    if needs_wake:
        from mailer.service import wake
        await wake()
    response.headers['Cache-Control'] = 'private, no-store'
    return present(case, owner=True)


@router.get('/review/cases/{case_id}/survivor-intake', response_model=IntakeReceipt,
    summary='Read survivor preferences for authorized case handling',
    description='Read-only for same-organization staff and the currently assigned lawyer with sharing permission. '
        'Drafts and unrelated cases are hidden. Safe contact and support preferences are human case-handling instructions, '
        'not AI conclusions, evidence or consent for unrelated processing.')
async def read_review_intake(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    return present(await review_case(db, user, case_id))
