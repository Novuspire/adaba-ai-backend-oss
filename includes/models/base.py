import uuid
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column

from includes.utils.database import Base


def fk_column(
    target: str,
    *,
    nullable: bool = False,
    ondelete: str = "CASCADE",
    index: bool = True,
    **kwargs: Any,
) -> Any:
    """Helper to create a standard foreign key mapped_column with index and ondelete."""
    return mapped_column(
        ForeignKey(target, ondelete=ondelete),
        nullable=nullable,
        index=index,
        **kwargs,
    )


class UUIDMixin:
    """Mixin providing a UUID primary key column."""

    id: Mapped[UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )


class TimestampMixin:
    """Mixin providing timezone-aware `date_added` and `last_updated` audit timestamp columns."""

    date_added: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )
    last_updated: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )


class AbstractBaseModel(Base, UUIDMixin, TimestampMixin):
    """Abstract base class combining Base, UUIDMixin, and TimestampMixin.

    Inherit from this class for models requiring an auto-generated UUID primary key
    along with `date_added` and `last_updated` timestamp tracking.
    """

    __abstract__ = True
