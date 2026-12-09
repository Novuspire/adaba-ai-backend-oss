from enum import StrEnum
from typing import TYPE_CHECKING, Any, Optional
from uuid import UUID

from sqlalchemy import JSON, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from constants.models import TableNames
from includes.models import AbstractBaseModel, fk_column

if TYPE_CHECKING:
    from users.models.users import User


class AuditAction(StrEnum):
    """Enumeration of standard audit log actions."""

    CREATE = "create"
    RETRIEVE = "retrieve"
    LIST = "list"
    UPDATE = "update"
    DELETE = "delete"
    SUBMIT = "submit"
    EXPORT = "export"
    LOGIN = "login"
    LOGOUT = "logout"


class AuditLog(AbstractBaseModel):
    """Stores system-wide audit logs recording server and user actions."""

    __tablename__ = TableNames.AUDIT_LOG

    action: Mapped[str] = mapped_column(
        String(100),
        index=True,
        nullable=False,
        comment="Action performed (e.g., 'case.create', 'testimony.update', 'delete')",
    )
    resource_type: Mapped[Optional[str]] = mapped_column(
        String(100),
        index=True,
        nullable=True,
        comment="Target resource category (e.g., 'case', 'testimony', 'evidence', 'user')",
    )
    resource_id: Mapped[Optional[str]] = mapped_column(
        String(255),
        index=True,
        nullable=True,
        comment="ID of the target resource being operated on",
    )

    actor_id: Mapped[Optional[UUID]] = fk_column(
        f"{TableNames.USER}.id",
        nullable=True,
        ondelete="SET NULL",
        comment="User ID of the actor performing the action",
    )
    actor_email: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
        comment="Email of the actor at the time of the action",
    )
    actor_ip: Mapped[Optional[str]] = mapped_column(
        String(45),
        nullable=True,
        comment="Client IP address (IPv4/IPv6)",
    )
    user_agent: Mapped[Optional[str]] = mapped_column(
        String(500),
        nullable=True,
        comment="Client User-Agent header",
    )

    status_code: Mapped[Optional[int]] = mapped_column(
        Integer,
        nullable=True,
        comment="HTTP response status code or operation result code",
    )
    description: Mapped[Optional[str]] = mapped_column(
        Text(),
        nullable=True,
        comment="Human-readable explanation of what occurred",
    )
    details: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSON,
        default=dict,
        server_default="{}",
        nullable=True,
        comment="Arbitrary contextual metadata and payload diffs",
    )

    actor: Mapped[Optional["User"]] = relationship()
