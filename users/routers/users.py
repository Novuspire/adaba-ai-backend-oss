from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from workspace.models.preferences import WorkspacePreference
from feedback.cleanup import delete_user_feedback
from assets.models.assets import Asset
from cases.models.cases import Case, CaseDocument, CaseEvidence, Testimony
from configs.email import email_settings
from includes.services import get_storage_service
from includes.services.messaging.email import get_email_service, render_email
from includes.utils.database import get_db
from includes.utils.security import generate_numeric_otp
from system.models.audit import AuditAction
from system.services.audit import log_audit_event
from users.dependencies import get_current_user
from users.models.auth import OneTimePassword, OTPPurpose
from users.models.users import User
from users.identity import account_display_name
from users.schemas import (
    UserDeleteConfirmRequest,
    UserDeleteConfirmResponse,
    UserDeleteInitiateResponse,
    UserResponse,
    UserUpdate,
)

users_router = APIRouter(prefix="/users", tags=["Users"])


@users_router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current logged-in user profile",
)
async def get_me(
    current_user: User = Depends(get_current_user),
) -> UserResponse:
    return UserResponse.model_validate(current_user)


@users_router.patch(
    "/me",
    response_model=UserResponse,
    summary="Update current logged-in user's names and survivor alias",
)
async def update_me(
    user_update: UserUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    alias_provided = "survivor_alias" in user_update.model_fields_set
    if alias_provided and current_user.role != "survivor":
        raise HTTPException(status_code=403, detail="Only survivors can update a survivor alias.")
    if user_update.first_name is not None:
        current_user.first_name = user_update.first_name
    if user_update.last_name is not None:
        current_user.last_name = user_update.last_name
    if alias_provided:
        current_user.survivor_alias = user_update.survivor_alias
        await db.execute(update(Case).where(Case.user_id == current_user.id,
            Case.survivor_alias.is_distinct_from(user_update.survivor_alias)).values(
            survivor_alias=user_update.survivor_alias))

    db.add(current_user)
    await db.flush()
    await db.refresh(current_user)

    await log_audit_event(
        db,
        action=AuditAction.UPDATE,
        resource_type="user",
        resource_id=current_user.id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"User '{current_user.email}' updated profile",
        details={
            "first_name": current_user.first_name,
            "last_name": current_user.last_name,
            "fields": sorted(user_update.model_fields_set),
        },
    )
    await db.commit()

    return UserResponse.model_validate(current_user)


@users_router.post(
    "/me/delete/initiate",
    response_model=UserDeleteInitiateResponse,
    summary="Initiate user account deletion (Step 1)",
    description=(
        "Initiates the dangerous account deletion process. Generates a one-time verification "
        "code (OTP), dispatches it to the user's registered email address, and logs the attempt."
    ),
)
async def initiate_account_deletion(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> UserDeleteInitiateResponse:
    target_key = f"account_deletion:{current_user.id}:{current_user.email}"
    await db.execute(
        delete(OneTimePassword).where(
            OneTimePassword.target == target_key,
            OneTimePassword.purpose == OTPPurpose.ACCOUNT_DELETION,
        )
    )

    otp_code = generate_numeric_otp(6)
    expires_in_minutes = 15
    otp_expires = datetime.now(timezone.utc) + timedelta(minutes=expires_in_minutes)

    otp_record = OneTimePassword(
        code=otp_code,
        purpose=OTPPurpose.ACCOUNT_DELETION,
        target=target_key,
        expires_at=otp_expires,
        user_id=current_user.id,
    )
    db.add(otp_record)

    email_html = render_email(
        "account_deletion.html",
        {
            "user_name": account_display_name(current_user),
            "user_email": current_user.email,
            "otp_code": otp_code,
            "expires_in_minutes": expires_in_minutes,
        },
        template_dir="users/templates",
    )

    email_service = get_email_service()
    await email_service.send_simple(
        to=current_user.email,
        subject=f"{email_settings.brand_name} - Confirm Account Deletion",
        html=email_html,
        text=f"Your verification code to delete your account ({current_user.email}) is: {otp_code}. It expires in {expires_in_minutes} minutes.",
    )

    await log_audit_event(
        db,
        action="user.delete_initiated",
        resource_type="user",
        resource_id=current_user.id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Account deletion OTP dispatched to {current_user.email}",
        details={"email": current_user.email},
    )

    await db.commit()

    return UserDeleteInitiateResponse(
        message="Account deletion verification code dispatched. Please check your registered email to confirm.",
        expires_in_minutes=expires_in_minutes,
        target_email=current_user.email,
    )


@users_router.post(
    "/me/delete/confirm",
    response_model=UserDeleteConfirmResponse,
    summary="Confirm user account deletion with OTP (Step 2)",
    description=(
        "Verifies the one-time password (OTP) and permanently deletes the user account, "
        "including all owned cases, testimonies, evidence, documents, and media assets."
    ),
)
async def confirm_account_deletion(
    payload: UserDeleteConfirmRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> UserDeleteConfirmResponse:
    # 1. Look up deletion OTP
    target_key = f"account_deletion:{current_user.id}:{current_user.email}"
    otp_query = (
        select(OneTimePassword)
        .where(
            OneTimePassword.target == target_key,
            OneTimePassword.purpose == OTPPurpose.ACCOUNT_DELETION,
        )
        .order_by(OneTimePassword.date_added.desc())
    )
    otp_res = await db.execute(otp_query)
    otp_record = otp_res.scalar_one_or_none()

    if otp_record is None or not otp_record.is_valid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid, expired, or exhausted verification code. Please initiate account deletion again.",
        )

    if otp_record.code != payload.otp.strip():
        otp_record.attempts += 1
        await log_audit_event(
            db,
            action="user.delete_failed",
            resource_type="user",
            resource_id=current_user.id,
            actor_id=current_user.id,
            actor_email=current_user.email,
            description=f"Failed OTP attempt for account deletion ({current_user.email})",
            details={"email": current_user.email, "attempts": otp_record.attempts},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid verification code.",
        )

    cases_query = (
        select(Case)
        .where(Case.user_id == current_user.id)
        .options(
            selectinload(Case.testimonies).selectinload(Testimony.media),
            selectinload(Case.evidences).selectinload(CaseEvidence.media),
            selectinload(Case.documents).selectinload(CaseDocument.media),
        )
    )
    cases_res = await db.execute(cases_query)
    user_cases = cases_res.scalars().all()

    testimonies_query = (
        select(Testimony)
        .where(Testimony.user_id == current_user.id)
        .options(selectinload(Testimony.media))
    )
    testimonies_res = await db.execute(testimonies_query)
    standalone_testimonies = testimonies_res.scalars().all()

    media_assets: list[Asset] = []
    for c in user_cases:
        for t in c.testimonies:
            if t.media and t.media not in media_assets:
                media_assets.append(t.media)
        for e in c.evidences:
            if e.media and e.media not in media_assets:
                media_assets.append(e.media)
        for d in c.documents:
            if d.media and d.media not in media_assets:
                media_assets.append(d.media)

    for st in standalone_testimonies:
        if st.media and st.media not in media_assets:
            media_assets.append(st.media)

    storage_service = get_storage_service()
    for media_asset in media_assets:
        try:
            await storage_service.delete(
                key=media_asset.storage_key,
                bucket=media_asset.bucket,
            )
        except Exception:
            pass
        await db.delete(media_asset)

    from cases.transcription import remove_recordings
    await remove_recordings(db, user_id=current_user.id)
    await db.delete(otp_record)

    deleted_email = current_user.email
    await log_audit_event(
        db,
        action=AuditAction.DELETE,
        resource_type="user",
        resource_id=current_user.id,
        actor_id=current_user.id,
        actor_email=deleted_email,
        description=f"User account '{deleted_email}' permanently deleted after OTP verification",
        details={
            "email": deleted_email,
            "cases_deleted": len(user_cases),
            "media_assets_removed": len(media_assets),
        },
    )

    await db.execute(delete(WorkspacePreference).where(WorkspacePreference.user_id == current_user.id))
    await delete_user_feedback(db, current_user.id)
    await db.delete(current_user)
    await db.commit()

    return UserDeleteConfirmResponse(
        message=f"Your account '{deleted_email}' and all associated data have been permanently deleted.",
        deleted_email=deleted_email,
    )
