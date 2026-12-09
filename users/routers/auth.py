from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import delete, select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from configs.email import email_settings
from configs.auth import auth_settings
from includes.services.messaging.email import get_email_service, render_email
from includes.utils.database import get_db
from includes.utils.security import (
    create_access_token,
    generate_numeric_otp,
    generate_secure_token,
    hash_password,
    verify_password,
)
from users.dependencies import get_current_user
from users.models.auth import AuthToken, AuthTokenType, OneTimePassword, OTPPurpose
from users.models.users import User
from users.identity import account_display_name
from users.schemas import (
    MessageResponse,
    PasswordChangeConfirm,
    PasswordChangeRequest,
    SurvivorCreate,
    TokenRefreshRequest,
    TokenRefreshResponse,
    TokenResponse,
    UserCreate,
    LawyerCreate,
    UserLogin,
    UserResponse,
)

auth_router = APIRouter(prefix="/auth", tags=["Authentication"])


@auth_router.post(
    "/signup",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user",
)
async def signup(
    user_in: SurvivorCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    return await create_account(user_in, request, db, role="survivor", survivor_alias=user_in.survivor_alias)


@auth_router.post(
    "/signup/lawyer", response_model=TokenResponse, status_code=status.HTTP_201_CREATED,
    summary="Register a lawyer with an unverified professional profile",
    description="Public self-registration. Creates only a lawyer role in this deployment’s default organization. Complete the professional profile before receiving assignments; this is not external licence verification. Existing accounts cannot change roles through signup.",
)
async def signup_lawyer(user_in: LawyerCreate, request: Request, db: AsyncSession = Depends(get_db)) -> TokenResponse:
    if not user_in.first_name.strip() or not user_in.last_name.strip():
        raise HTTPException(422, "First and last names are required.")
    if len(user_in.password.encode("utf-8")) > 72:
        raise HTTPException(422, "Password must not exceed 72 bytes.")
    return await create_account(user_in, request, db, role="lawyer")


async def create_account(user_in: UserCreate, request: Request, db: AsyncSession, *,
                         role: str, survivor_alias: str | None = None) -> TokenResponse:
    email = str(user_in.email).strip().lower()
    existing_query = select(User).where(func.lower(User.email) == email)
    existing_result = await db.execute(existing_query)
    if existing_result.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A user with this email address already exists.",
        )

    new_user = User(
        email=email,
        role=role,
        first_name=user_in.first_name.strip() if user_in.first_name else None,
        last_name=user_in.last_name.strip() if user_in.last_name else None,
        survivor_alias=survivor_alias,
        password_hash=hash_password(user_in.password),
    )
    db.add(new_user)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(400, "A user with this email address already exists.") from None

    access_token = create_access_token(subject=str(new_user.id))
    refresh_token = generate_secure_token()
    refresh_expires = datetime.now(timezone.utc) + timedelta(
        days=auth_settings.refresh_token_expire_days
    )

    auth_token = AuthToken(
        token=refresh_token,
        token_type=AuthTokenType.REFRESH,
        expires_at=refresh_expires,
        user_id=new_user.id,
        user_agent=request.headers.get("user-agent"),
        ip_address=request.client.host if request.client else None,
    )
    db.add(auth_token)

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        user=UserResponse.model_validate(new_user),
    )


@auth_router.post(
    "/signin",
    response_model=TokenResponse,
    summary="Authenticate and sign in a user",
)
async def signin(
    credentials: UserLogin,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    query = select(User).where(User.email == credentials.email)
    result = await db.execute(query)
    user = result.scalar_one_or_none()

    if user is None or not user.password_hash:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if not verify_password(credentials.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    access_token = create_access_token(subject=str(user.id))
    refresh_token = generate_secure_token()
    refresh_expires = datetime.now(timezone.utc) + timedelta(
        days=auth_settings.refresh_token_expire_days
    )

    auth_token = AuthToken(
        token=refresh_token,
        token_type=AuthTokenType.REFRESH,
        expires_at=refresh_expires,
        user_id=user.id,
        user_agent=request.headers.get("user-agent"),
        ip_address=request.client.host if request.client else None,
    )
    db.add(auth_token)

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        user=UserResponse.model_validate(user),
    )


@auth_router.post(
    "/refresh",
    response_model=TokenRefreshResponse,
    summary="Refresh an expired access token",
)
async def refresh_token(
    payload: TokenRefreshRequest,
    db: AsyncSession = Depends(get_db),
) -> TokenRefreshResponse:
    query = select(AuthToken).where(AuthToken.token == payload.refresh_token)
    result = await db.execute(query)
    token_record = result.scalar_one_or_none()

    if token_record is None or not token_record.is_valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, expired, or revoked refresh token.",
        )

    new_access_token = create_access_token(subject=str(token_record.user_id))
    return TokenRefreshResponse(access_token=new_access_token)


@auth_router.post(
    "/logout",
    response_model=MessageResponse,
    summary="Revoke a refresh token / session",
)
async def logout(
    payload: TokenRefreshRequest,
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    query = select(AuthToken).where(AuthToken.token == payload.refresh_token)
    result = await db.execute(query)
    token_record = result.scalar_one_or_none()

    if token_record is not None:
        token_record.is_revoked = True

    return MessageResponse(message="Successfully signed out.")


@auth_router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current authenticated user profile",
)
async def get_me(
    current_user: User = Depends(get_current_user),
) -> UserResponse:
    return UserResponse.model_validate(current_user)


@auth_router.post(
    "/change-password/request",
    response_model=MessageResponse,
    summary="Request a password change OTP verification code via email",
)
async def request_password_change_otp(
    payload: PasswordChangeRequest,
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    if not payload.email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email address is required to request a password change.",
        )

    query = select(User).where(User.email == payload.email)
    result = await db.execute(query)
    user = result.scalar_one_or_none()

    if user is not None:
        await db.execute(
            delete(OneTimePassword).where(
                OneTimePassword.target == user.email,
                OneTimePassword.purpose == OTPPurpose.PASSWORD_RESET,
            )
        )

        otp_code = generate_numeric_otp(6)
        otp_expires = datetime.now(timezone.utc) + timedelta(minutes=15)

        otp_record = OneTimePassword(
            code=otp_code,
            purpose=OTPPurpose.PASSWORD_RESET,
            target=user.email,
            expires_at=otp_expires,
            user_id=user.id,
        )
        db.add(otp_record)

        email_html = render_email(
            "password_reset.html",
            {
                "user_name": account_display_name(user),
                "otp_code": otp_code,
                "expires_in_minutes": 15,
            },
            template_dir="users/templates",
        )

        email_service = get_email_service()
        await email_service.send_simple(
            to=user.email,
            subject=f"{email_settings.brand_name} - Password Change Verification Code",
            html=email_html,
            text=f"Your {email_settings.brand_name} verification code is: {otp_code}. It expires in 15 minutes.",
        )

    return MessageResponse(
        message="If this email is registered, a password change verification code has been sent."
    )


@auth_router.post(
    "/change-password/confirm",
    response_model=MessageResponse,
    summary="Confirm password change with OTP and set a new password",
)
async def confirm_password_change(
    payload: PasswordChangeConfirm,
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    if not payload.email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email address is required.",
        )

    user_query = select(User).where(User.email == payload.email)
    user_result = await db.execute(user_query)
    user = user_result.scalar_one_or_none()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid email or verification code.",
        )

    otp_query = (
        select(OneTimePassword)
        .where(
            OneTimePassword.target == payload.email,
            OneTimePassword.purpose == OTPPurpose.PASSWORD_RESET,
        )
        .order_by(OneTimePassword.date_added.desc())
    )
    otp_result = await db.execute(otp_query)
    otp_record = otp_result.scalar_one_or_none()

    if otp_record is None or not otp_record.is_valid:
        now = datetime.now(timezone.utc)
        await db.execute(
            delete(OneTimePassword).where(
                OneTimePassword.target == payload.email,
                OneTimePassword.expires_at < now,
            )
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid, expired, or exhausted verification code.",
        )

    if otp_record.code != payload.otp:
        otp_record.attempts += 1
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid verification code.",
        )

    now = datetime.now(timezone.utc)
    await db.execute(
        delete(OneTimePassword).where(
            OneTimePassword.target == payload.email,
            (OneTimePassword.id == otp_record.id) | (OneTimePassword.expires_at < now),
        )
    )

    user.password_hash = hash_password(payload.new_password)

    tokens_query = select(AuthToken).where(
        AuthToken.user_id == user.id,
        AuthToken.is_revoked == False,  # noqa: E712
    )
    tokens_res = await db.execute(tokens_query)
    for token in tokens_res.scalars():
        token.is_revoked = True

    return MessageResponse(
        message="Password has been successfully changed. Please sign in with your new password."
    )
