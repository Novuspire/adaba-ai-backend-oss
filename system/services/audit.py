from typing import Any, Optional
from uuid import UUID

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from system.models.audit import AuditLog


async def log_audit_event(
    db: AsyncSession,
    *,
    action: str,
    resource_type: Optional[str] = None,
    resource_id: Optional[str | UUID] = None,
    actor_id: Optional[UUID] = None,
    actor_email: Optional[str] = None,
    actor_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
    status_code: Optional[int] = None,
    description: Optional[str] = None,
    details: Optional[dict[str, Any]] = None,
    request: Optional[Request] = None,
) -> AuditLog:
    """Creates and persists an audit log record.

    If a FastAPI `Request` is provided, automatically extracts client IP
    and User-Agent header if not explicitly provided.
    """
    client_ip = actor_ip
    client_ua = user_agent

    if request is not None:
        if client_ip is None:
            forwarded = request.headers.get("x-forwarded-for")
            if forwarded:
                client_ip = forwarded.split(",")[0].strip()
            elif request.client:
                client_ip = request.client.host
        if client_ua is None:
            client_ua = request.headers.get("user-agent")

    log_entry = AuditLog(
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None,
        actor_id=actor_id,
        actor_email=actor_email,
        actor_ip=client_ip,
        user_agent=client_ua,
        status_code=status_code,
        description=description,
        details=details or {},
    )
    db.add(log_entry)
    await db.flush()
    return log_entry
