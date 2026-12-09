from typing import TYPE_CHECKING, Optional
from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column, relationship
from constants.models import TableNames
from includes.models import AbstractBaseModel

if TYPE_CHECKING:
    from cases.models.cases import Case, Testimony
    from users.models.auth import AuthToken, OneTimePassword


class User(AbstractBaseModel):
    __tablename__ = TableNames.USER

    first_name: Mapped[Optional[str]] = mapped_column(String(255))
    last_name: Mapped[Optional[str]] = mapped_column(String(255))
    survivor_alias: Mapped[Optional[str]] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(
        String(255), unique=True, index=True, nullable=False
    )
    password_hash: Mapped[Optional[str]] = mapped_column(String(255))

    role: Mapped[str] = mapped_column(String(20), default="survivor", server_default="survivor", nullable=False)
    organization_key: Mapped[str] = mapped_column(String(64), default="default", server_default="default", nullable=False)

    # Relationships
    cases: Mapped[list["Case"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", foreign_keys="Case.user_id"
    )
    testimonies: Mapped[list["Testimony"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    auth_tokens: Mapped[list["AuthToken"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    one_time_passwords: Mapped[list["OneTimePassword"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
