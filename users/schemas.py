from includes.schemas import TimestampResponse
from datetime import datetime
from typing import Annotated, Literal, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints


class UserBase(BaseModel):
    """Base user schema containing shared attributes."""

    email: EmailStr
    first_name: Optional[str] = None
    last_name: Optional[str] = None


class UserCreate(UserBase):
    """Schema for user registration."""

    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=6, description="Plaintext password")


class LawyerCreate(UserCreate):
    """Public lawyer signup; role and assignment eligibility are server owned."""

    first_name: str = Field(min_length=1, max_length=255)
    last_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=10, max_length=72)


SurvivorAlias = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00-\x1f\x7f-\x9f]+$",
)]


class SurvivorCreate(UserCreate):
    """An optional API field for clients that registered before the alias form."""

    survivor_alias: SurvivorAlias | None = None


class UserLogin(BaseModel):
    """Schema for user credentials authentication."""

    email: EmailStr
    password: str


class UserUpdate(BaseModel):
    """Only basic profile fields; never role, organization, email or password."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    first_name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    last_name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    survivor_alias: SurvivorAlias | None = Field(default=None, description="Survivor-controlled alias across existing and new reports and message labels. Send null to clear it.")


class UserResponse(UserBase, TimestampResponse):
    """Public user response schema."""

    model_config = ConfigDict(from_attributes=True)

    role: Literal["survivor", "lawyer", "organisation"] = "survivor"
    survivor_alias: str | None = None
    id: UUID
    date_added: datetime
    last_updated: datetime


class TokenResponse(BaseModel):
    """Response containing access token, refresh token, and user payload."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserResponse


class TokenRefreshRequest(BaseModel):
    """Request payload for exchanging a refresh token."""

    refresh_token: str


class TokenRefreshResponse(BaseModel):
    """Response containing a renewed access token."""

    access_token: str
    token_type: str = "bearer"


class PasswordChangeRequest(BaseModel):
    """Payload to request a password change verification OTP."""

    email: Optional[EmailStr] = None


class PasswordChangeConfirm(BaseModel):
    """Payload to confirm password change with OTP."""

    email: Optional[EmailStr] = None
    otp: str = Field(min_length=4, max_length=10, description="Verification OTP code")
    new_password: str = Field(min_length=6, description="New password")


class MessageResponse(BaseModel):
    """Generic message response."""

    message: str


class UserDeleteInitiateResponse(BaseModel):
    """Schema returned after initiating account deletion."""

    message: str
    expires_in_minutes: int
    target_email: str


class UserDeleteConfirmRequest(BaseModel):
    """Schema for confirming account deletion with OTP."""

    otp: str = Field(min_length=4, max_length=10, description="Verification OTP code")


class UserDeleteConfirmResponse(BaseModel):
    """Schema returned after successful account deletion."""

    message: str
    deleted_email: str
