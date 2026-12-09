"""Organization-controlled staff onboarding, independent of the email provider."""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from configs.app import app_settings
from configs.email import email_settings, EmailProvider
from includes.services.messaging.email import get_email_service
from includes.utils.database import get_db
from includes.utils.security import hash_password
from system.services.audit import log_audit_event
from users.authorization import has_role
from users.dependencies import get_current_user, get_optional_current_user
from users.models.invitations import StaffInvitation
from users.models.users import User

router = APIRouter(tags=['Staff invitations'])


class InviteInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: EmailStr
    role: Literal['organisation', 'lawyer']


class TokenInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field(min_length=32, max_length=128)


class AcceptInput(TokenInput):
    first_name: str = Field(default='', max_length=100)
    last_name: str = Field(default='', max_length=100)
    password: str | None = Field(default=None, min_length=10, max_length=72)


class InviteView(BaseModel):
    id: UUID
    email: str
    role: Literal['organisation', 'lawyer']
    status: Literal['pending', 'accepted', 'revoked', 'expired']
    expires_at: datetime
    last_sent_at: datetime


class PreviewResponse(BaseModel):
    role: Literal['organisation', 'lawyer']
    email_hint: str
    existing_account: bool
    expires_at: datetime


class AcceptResponse(BaseModel):
    message: str
    role: Literal['organisation', 'lawyer']
    user_created: bool


def utcnow():
    return datetime.now(timezone.utc)


def aware(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def view(invite):
    state = 'accepted' if invite.accepted_at else 'revoked' if invite.revoked_at else 'expired' if aware(invite.expires_at) <= utcnow() else 'pending'
    return InviteView(id=invite.id, email=invite.email, role=invite.role, status=state,
                      expires_at=invite.expires_at, last_sent_at=invite.last_sent_at)


async def staff(user=Depends(get_current_user)):
    if not has_role(user, 'organisation'):
        raise HTTPException(403, 'Only organization staff can manage invitations.')
    return user


async def matching_user(db, email, *, lock=False):
    query = select(User).where(func.lower(User.email) == email)
    if lock:
        query = query.with_for_update()
    users = (await db.scalars(query)).all()
    if len(users) > 1:
        raise HTTPException(409, 'This email requires operator review before it can be invited.')
    return users[0] if users else None


def check_member(member, organization, role):
    if member and (member.organization_key != organization or member.role not in ('survivor', role)):
        raise HTTPException(409, 'This account cannot be invited to this organization and role.')


async def deliver(invite, raw_token):
    # Console email prints message bodies: never log a live invitation credential.
    if email_settings.provider == EmailProvider.CONSOLE:
        raise HTTPException(503, 'Configure an email provider before sending invitations.')
    origin = app_settings.frontend_url.rstrip('/')
    parsed = urlsplit(origin)
    if parsed.scheme not in ('https', 'http') or not parsed.netloc or parsed.query or parsed.fragment or (parsed.scheme == 'http' and parsed.hostname not in ('localhost', '127.0.0.1')):
        raise HTTPException(503, 'Configure a secure application frontend URL before sending invitations.')
    role = 'organization staff' if invite.role == 'organisation' else 'a lawyer'
    link = f'{origin}/invitations/accept#token={raw_token}'
    service = get_email_service()
    try:
        result = await service.send_simple(to=invite.email,
            subject=f'{email_settings.brand_name} - invitation',
            text=f'You have been invited to join {email_settings.brand_name} as {role}.\n\nAccept your invitation: {link}\n\nThis link expires in 72 hours and can be used once. If you were not expecting this invitation, ignore this email.')
        if not result.success:
            raise HTTPException(502, 'The invitation email could not be sent. Please try again.')
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, 'The invitation email could not be sent. Please try again.') from None
    finally:
        await service.close()


async def audit(db, invite, user, description):
    await log_audit_event(db, action='update', resource_type='staff_invitation', resource_id=invite.id,
        actor_id=user.id, actor_email=user.email, description=description,
        details={'role': invite.role, 'organization_key': invite.organization_key})


@router.get('/staff/invitations', response_model=list[InviteView], summary='List invitations for your organization')
async def list_invites(response: Response, db: AsyncSession = Depends(get_db), user=Depends(staff)):
    response.headers['Cache-Control'] = 'private, no-store'
    rows = (await db.scalars(select(StaffInvitation).where(StaffInvitation.organization_key == user.organization_key)
                           .order_by(StaffInvitation.last_sent_at.desc()).limit(100))).all()
    return [view(row) for row in rows]


@router.post('/staff/invitations', response_model=InviteView, status_code=201, summary='Email a staff or lawyer invitation')
async def create_invite(payload: InviteInput, db: AsyncSession = Depends(get_db), user=Depends(staff)):
    email = str(payload.email).lower()
    await db.get(User, user.id, with_for_update=True)
    existing = await db.scalar(select(StaffInvitation).where(StaffInvitation.email == email).with_for_update())
    if existing and (existing.organization_key != user.organization_key or existing.accepted_at or view(existing).status == 'pending'):
        raise HTTPException(409, 'An invitation for this email already exists. Resend it from the invitation list or ask an operator to review it.')
    member = await matching_user(db, email)
    check_member(member, user.organization_key, payload.role)
    if member and member.role == payload.role:
        raise HTTPException(409, 'This account already has this role.')
    recent = await db.scalar(select(func.count()).select_from(StaffInvitation).where(
        StaffInvitation.organization_key == user.organization_key, StaffInvitation.last_sent_at > utcnow() - timedelta(hours=1)))
    if recent >= 100:
        raise HTTPException(429, 'Invitation limit reached. Please try again later.')
    raw = secrets.token_urlsafe(32)
    invite = existing or StaffInvitation(email=email, organization_key=user.organization_key)
    invite.role, invite.invited_by_id = payload.role, user.id
    invite.token_hash = hashlib.sha256(raw.encode()).hexdigest()
    invite.expires_at, invite.last_sent_at = utcnow()+timedelta(hours=72), utcnow()
    invite.revoked_at = None
    db.add(invite)
    try:
        await db.flush()
        await audit(db, invite, user, 'Staff invitation sent')
        await deliver(invite, raw)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, 'Another invitation was created for this email. Reload the list.') from None
    return view(invite)


@router.post('/staff/invitations/{invite_id}/{action}', response_model=InviteView, summary='Resend or revoke an invitation')
async def change_invite(invite_id: UUID, action: Literal['resend', 'revoke'], db: AsyncSession = Depends(get_db), user=Depends(staff)):
    invite = await db.scalar(select(StaffInvitation).where(StaffInvitation.id == invite_id,
        StaffInvitation.organization_key == user.organization_key).with_for_update())
    if not invite:
        raise HTTPException(404, 'Invitation was not found.')
    if invite.accepted_at:
        raise HTTPException(409, 'This invitation has already been accepted.')
    if action == 'revoke':
        invite.revoked_at = utcnow()
    else:
        if aware(invite.last_sent_at) > utcnow()-timedelta(seconds=60):
            raise HTTPException(429, 'Wait a minute before resending this invitation.')
        member = await matching_user(db, invite.email)
        check_member(member, invite.organization_key, invite.role)
        if member and member.role == invite.role:
            raise HTTPException(409, 'This account already has this role.')
        invite.invited_by_id = user.id
        raw = secrets.token_urlsafe(32)
        invite.token_hash = hashlib.sha256(raw.encode()).hexdigest()
        invite.expires_at, invite.last_sent_at, invite.revoked_at = utcnow()+timedelta(hours=72), utcnow(), None
        await deliver(invite, raw)
    await audit(db, invite, user, f'Staff invitation {action}')
    await db.commit()
    return view(invite)


async def valid_invite(db, token):
    invite = await db.scalar(select(StaffInvitation).where(
        StaffInvitation.token_hash == hashlib.sha256(token.encode()).hexdigest()).with_for_update())
    if not invite or invite.accepted_at or invite.revoked_at or aware(invite.expires_at) <= utcnow():
        raise HTTPException(410, 'This invitation is invalid, expired or already used. Ask your organization for a new invitation.')
    inviter = await db.get(User, invite.invited_by_id) if invite.invited_by_id else None
    if not inviter or not has_role(inviter, 'organisation') or inviter.organization_key != invite.organization_key:
        raise HTTPException(410, 'Ask your organization for a new invitation.')
    return invite


@router.post('/auth/invitations/preview', response_model=PreviewResponse, summary='Check an invitation without accepting it')
async def preview(payload: TokenInput, response: Response, db: AsyncSession = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    invite = await valid_invite(db, payload.token)
    member = await matching_user(db, invite.email)
    return {'role': invite.role, 'email_hint': invite.email[:1]+'***@'+invite.email.split('@')[1],
            'existing_account': member is not None, 'expires_at': invite.expires_at}


@router.post('/auth/invitations/accept', response_model=AcceptResponse, summary='Accept an invitation and activate the invited role', description='New recipients choose a password. Existing recipients must authenticate as the invited email; their password and organization are never overwritten. Invitations are single-use, expire after 72 hours, and cannot choose their own role or organization. Invited lawyers remain unverified until they complete their professional profile through PUT /lawyer/profile, and cannot receive new case assignments before then.')
async def accept(payload: AcceptInput, db: AsyncSession = Depends(get_db), user=Depends(get_optional_current_user)):
    invite = await valid_invite(db, payload.token)
    member = await matching_user(db, invite.email, lock=True)
    check_member(member, invite.organization_key, invite.role)
    created = member is None
    if member:
        if not user or user.id != member.id:
            raise HTTPException(403, 'Sign in with the invited email, then reopen this invitation.')
        if payload.password:
            raise HTTPException(422, 'Existing accounts keep their current password.')
    else:
        if not payload.password or len(payload.password.encode('utf8')) > 72 or not payload.password.strip():
            raise HTTPException(422, 'Choose a password of at least 10 characters and no more than 72 UTF-8 bytes.')
        if not payload.first_name.strip() or not payload.last_name.strip():
            raise HTTPException(422, 'Enter your first and last names.')
        member = User(email=invite.email, first_name=payload.first_name.strip(), last_name=payload.last_name.strip(),
            password_hash=hash_password(payload.password), role=invite.role, organization_key=invite.organization_key)
        db.add(member)
    member.role = invite.role
    if invite.role == 'lawyer' and not created:
        from users.models.lawyer_profile import LawyerProfile
        profile = await db.scalar(select(LawyerProfile).where(LawyerProfile.user_id == member.id).with_for_update())
        if profile:
            profile.verified_at = None
    invite.accepted_at = utcnow()
    try:
        await db.flush()
        await audit(db, invite, member, 'Staff invitation accepted')
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, 'An account was just created for this email. Sign in and reopen the invitation.') from None
    return {'message': 'Invitation accepted.', 'role': invite.role, 'user_created': created}
