from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class AuditLogResponse(BaseModel):
    """Schema representing a system audit log record."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    action: str
    resource_type: Optional[str] = None
    resource_id: Optional[str] = None
    actor_id: Optional[UUID] = None
    actor_email: Optional[str] = None
    actor_ip: Optional[str] = None
    user_agent: Optional[str] = None
    status_code: Optional[int] = None
    description: Optional[str] = None
    details: Optional[dict[str, Any]] = Field(default_factory=dict)
    date_added: datetime
    last_updated: datetime


class PaginatedAuditLogsResponse(BaseModel):
    """Schema representing paginated audit log entries."""

    total: int
    limit: int
    offset: int
    items: list[AuditLogResponse]
