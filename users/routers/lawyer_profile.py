from datetime import datetime, timezone
from uuid import UUID
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from includes.utils.database import get_db
from system.services.audit import log_audit_event
from users.authorization import has_role
from users.dependencies import get_current_user
from users.models.users import User
from users.identity import survivor_display_name
from users.models.lawyer_profile import LawyerProfile, REQUIRED_PROFILE_FIELDS, profile_complete, profile_verified
from cases.models.cases import Case, CaseStatus

router = APIRouter(tags=['Lawyer profiles'])


class ProfileInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    country: str = Field(default='', max_length=100)
    city: str = Field(default='', max_length=100)
    professional_title: str = Field(default='', max_length=100)
    practising_jurisdiction: str = Field(default='', max_length=150)
    registration_body: str = Field(default='', max_length=150)
    registration_number: str = Field(default='', max_length=100)
    year_of_call: str = Field(default='', max_length=4)

    @field_validator('year_of_call')
    @classmethod
    def valid_year(cls, value):
        if value and (not value.isascii() or not value.isdigit() or len(value) != 4 or not 1900 <= int(value) <= datetime.now(timezone.utc).year):
            raise ValueError('Enter a valid year of call.')
        return value

    @field_validator('*', mode='before')
    @classmethod
    def clean(cls, value):
        return value.strip() if isinstance(value, str) else value


class ProfileResponse(ProfileInput):
    status: Literal["verified", "unverified"]
    verified_at: datetime | None
    years_of_experience: int | None = None
    missing_fields: list[str]


class AssignedCase(BaseModel):
    id: UUID
    case_no: str
    alias: str | None
    status: CaseStatus


class LawyerMember(BaseModel):
    id: UUID
    name: str
    email: str
    profile: ProfileResponse
    registered_at: datetime
    profile_updated_at: datetime | None
    assigned_cases: list[AssignedCase]


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def present(profile):
    values = {name: getattr(profile, name) if profile else '' for name in REQUIRED_PROFILE_FIELDS}
    year = profile.year_of_call if profile else ''
    return ProfileResponse(**values, year_of_call=year, years_of_experience=datetime.now(timezone.utc).year - int(year) if year and year.isdigit() else None, status='verified' if profile_verified(profile) else 'unverified',
        verified_at=utc(profile.verified_at) if profile_verified(profile) else None,
        missing_fields=[name for name, value in values.items() if not value.strip() and not (name == 'registration_body' and year)])


async def lawyer(user=Depends(get_current_user)):
    if not has_role(user, 'lawyer'):
        raise HTTPException(403, 'Only lawyers can update a lawyer profile.')
    return user


@router.get('/lawyer/profile', response_model=ProfileResponse, summary='Read your lawyer profile and assignment eligibility')
async def own_profile(response: Response, db: AsyncSession = Depends(get_db), user=Depends(lawyer)):
    response.headers['Cache-Control'] = 'private, no-store'
    return present(await db.scalar(select(LawyerProfile).where(LawyerProfile.user_id == user.id)))


@router.put('/lawyer/profile', response_model=ProfileResponse, summary='Save your profile; complete profiles become verified',
    description='Verification here means profile completion, not external licence validation. All six fields are required for new case assignments. Saving an incomplete profile removes eligibility for new assignments but preserves already assigned cases. Role, user identity, organization and verification status cannot be supplied by the caller.')
async def save_profile(payload: ProfileInput, db: AsyncSession = Depends(get_db), user=Depends(lawyer)):
    await db.get(User, user.id, with_for_update=True)
    profile = await db.scalar(select(LawyerProfile).where(LawyerProfile.user_id == user.id).with_for_update())
    if profile is None:
        profile = LawyerProfile(user_id=user.id)
        db.add(profile)
    for name, value in payload.model_dump(exclude_unset=True).items():
        setattr(profile, name, value)
    profile.verified_at = (profile.verified_at or datetime.now(timezone.utc)) if profile_complete(profile) else None
    await db.flush()
    await log_audit_event(db, action='update', resource_type='lawyer_profile', resource_id=profile.id,
        actor_id=user.id, actor_email=user.email, description='Lawyer profile saved',
        details={'status': 'verified' if profile_verified(profile) else 'unverified', 'verification_basis': 'profile_completion'})
    await db.commit()
    return present(profile)


@router.get('/staff/lawyers', response_model=list[LawyerMember], summary='Read lawyer profiles in your organization')
async def staff_lawyers(response: Response, db: AsyncSession = Depends(get_db), user=Depends(get_current_user)):
    if not has_role(user, 'organisation'):
        raise HTTPException(403, 'Only organization staff can view the lawyer directory.')
    response.headers['Cache-Control'] = 'private, no-store'
    rows = (await db.execute(select(User, LawyerProfile).outerjoin(LawyerProfile, LawyerProfile.user_id == User.id)
        .where(User.role == 'lawyer', User.organization_key == user.organization_key)
        .order_by(User.first_name, User.id).limit(100))).all()
    member_ids = [member.id for member, _ in rows]
    assigned = (await db.scalars(select(Case).where(
        Case.organization_key == user.organization_key,
        Case.assigned_lawyer_id.in_(member_ids), Case.status != CaseStatus.DRAFT,
    ).order_by(Case.last_updated.desc(), Case.id))).all() if member_ids else []
    assignments = {member_id: [] for member_id in member_ids}
    owner_ids = {case.user_id for case in assigned if case.user_id}
    aliases = dict((await db.execute(select(User.id, User.survivor_alias).where(User.id.in_(owner_ids)))).all()) if owner_ids else {}
    for case in assigned:
        assignments[case.assigned_lawyer_id].append(AssignedCase(
            id=case.id, case_no=case.case_no, alias=survivor_display_name(case, aliases.get(case.user_id)), status=case.status))
    return [LawyerMember(id=member.id, name=' '.join(filter(None,[member.first_name,member.last_name])) or member.email,
        email=member.email, profile=present(profile), registered_at=utc(member.date_added), profile_updated_at=utc(profile.last_updated) if profile else None,
        assigned_cases=assignments[member.id]) for member, profile in rows]
