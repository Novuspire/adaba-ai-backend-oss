from datetime import datetime, timezone
from enum import StrEnum
from typing import TYPE_CHECKING, Optional
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from constants.models import TableNames
from includes.models import AbstractBaseModel, fk_column

if TYPE_CHECKING:
    from users.models.users import User


class AuthTokenType(StrEnum):
    REFRESH = "refresh"
    ACCESS = "access"
    SESSION = "session"
    API_KEY = "api_key"


class OTPPurpose(StrEnum):
    LOGIN = "login"
    EMAIL_VERIFICATION = "email_verification"
    PASSWORD_RESET = "password_reset"
    TWO_FACTOR = "two_factor"
    CASE_DELETION = "case_deletion"
    ACCOUNT_DELETION = "account_deletion"




class AuthToken(AbstractBaseModel):
    """Authentication and refresh token model."""

    __tablename__ = TableNames.AUTH_TOKEN

    token: Mapped[str] = mapped_column(
        String(512), unique=True, index=True, nullable=False
    )
    token_type: Mapped[AuthTokenType] = mapped_column(
        String(30), default=AuthTokenType.REFRESH, nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    is_revoked: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, index=True
    )

    # Optional client / session metadata
    user_agent: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(45), nullable=True)

    # Parent User relation
    user_id: Mapped[UUID] = fk_column(
        f"{TableNames.USER}.id", nullable=False, ondelete="CASCADE"
    )
    user: Mapped["User"] = relationship(back_populates="auth_tokens")

    @property
    def is_expired(self) -> bool:
        if self.expires_at.tzinfo is None:
            return datetime.now(timezone.utc).replace(tzinfo=None) > self.expires_at
        return datetime.now(timezone.utc) > self.expires_at

    @property
    def is_valid(self) -> bool:
        return not self.is_revoked and not self.is_expired


class OneTimePassword(AbstractBaseModel):
    """One Time Password (OTP) model for login, verification, and password resets."""

    __tablename__ = TableNames.ONE_TIME_PASSWORD

    code: Mapped[str] = mapped_column(
        String(255), index=True, nullable=False
    )
    purpose: Mapped[OTPPurpose] = mapped_column(
        String(30), default=OTPPurpose.LOGIN, nullable=False
    )
    target: Mapped[Optional[str]] = mapped_column(
        String(255), index=True, nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    is_used: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, index=True
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)

    # Optional relation to User (nullable if user hasn't completed registration)
    user_id: Mapped[Optional[UUID]] = fk_column(
        f"{TableNames.USER}.id", nullable=True, ondelete="CASCADE"
    )
    user: Mapped[Optional["User"]] = relationship(
        back_populates="one_time_passwords"
    )

    @property
    def is_expired(self) -> bool:
        if self.expires_at.tzinfo is None:
            return datetime.now(timezone.utc).replace(tzinfo=None) > self.expires_at
        return datetime.now(timezone.utc) > self.expires_at

    @property
    def is_valid(self) -> bool:
        return (
            not self.is_used
            and not self.is_expired
            and self.attempts < self.max_attempts
        )
