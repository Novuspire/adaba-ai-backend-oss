from datetime import datetime
from uuid import UUID
from sqlalchemy import DateTime, String, and_, or_, func
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel, fk_column

REQUIRED_PROFILE_FIELDS = ('country', 'city', 'professional_title', 'practising_jurisdiction', 'registration_body', 'registration_number')


class LawyerProfile(AbstractBaseModel):
    __tablename__ = 'lawyer_profile'
    user_id: Mapped[UUID] = fk_column('user.id', nullable=False, unique=True)
    country: Mapped[str] = mapped_column(String(100), default='', nullable=False)
    city: Mapped[str] = mapped_column(String(100), default='', nullable=False)
    professional_title: Mapped[str] = mapped_column(String(100), default='', nullable=False)
    practising_jurisdiction: Mapped[str] = mapped_column(String(150), default='', nullable=False)
    registration_body: Mapped[str] = mapped_column(String(150), default='', nullable=False)
    registration_number: Mapped[str] = mapped_column(String(100), default='', nullable=False)
    year_of_call: Mapped[str] = mapped_column(String(4), default='', server_default='', nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def profile_complete(profile):
    return profile is not None and all((getattr(profile, name) or '').strip() or (name == 'registration_body' and (profile.year_of_call or '').strip()) for name in REQUIRED_PROFILE_FIELDS)


def profile_verified(profile):
    return bool(profile_complete(profile) and profile.verified_at)


def eligible_profile():
    return and_(LawyerProfile.verified_at.is_not(None), *[
        or_(func.length(func.trim(LawyerProfile.registration_body)) > 0, func.length(func.trim(LawyerProfile.year_of_call)) > 0) if name == 'registration_body' else func.length(func.trim(getattr(LawyerProfile, name))) > 0 for name in REQUIRED_PROFILE_FIELDS])
