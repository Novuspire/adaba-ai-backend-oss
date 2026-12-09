from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from includes.utils.database import get_db
from system.models.audit import AuditLog
from system.schemas import AuditLogResponse, PaginatedAuditLogsResponse
from users.authorization import is_developer
from users.dependencies import get_current_user
from users.models.users import User

def require_audit_reader(current_user: User = Depends(get_current_user)) -> None:
    if not is_developer(current_user):
        raise HTTPException(status_code=403, detail="System audit access is required.")


router = APIRouter(
    prefix="/system/audit-logs",
    tags=["System - Audit Logs"],
    dependencies=[Depends(require_audit_reader)],
)


@router.get(
    "",
    response_model=PaginatedAuditLogsResponse,
    summary="List audit logs",
    description="Queries and filters system-wide audit logs with pagination support.",
)
async def list_audit_logs(
    action: Optional[str] = Query(None, description="Filter by action name"),
    resource_type: Optional[str] = Query(None, description="Filter by resource type (e.g. 'case', 'testimony')"),
    resource_id: Optional[str] = Query(None, description="Filter by resource ID"),
    actor_id: Optional[UUID] = Query(None, description="Filter by actor user ID"),
    date_from: Optional[datetime] = Query(None, description="Filter logs on or after this timestamp"),
    date_to: Optional[datetime] = Query(None, description="Filter logs on or before this timestamp"),
    limit: int = Query(50, ge=1, le=200, description="Maximum number of items to return"),
    offset: int = Query(0, ge=0, description="Number of items to skip"),
    db: AsyncSession = Depends(get_db),
) -> PaginatedAuditLogsResponse:
    base_query = select(AuditLog)

    if action:
        base_query = base_query.where(AuditLog.action == action)
    if resource_type:
        base_query = base_query.where(AuditLog.resource_type == resource_type)
    if resource_id:
        base_query = base_query.where(AuditLog.resource_id == resource_id)
    if actor_id:
        base_query = base_query.where(AuditLog.actor_id == actor_id)
    if date_from:
        base_query = base_query.where(AuditLog.date_added >= date_from)
    if date_to:
        base_query = base_query.where(AuditLog.date_added <= date_to)

    # Count total
    count_query = select(func.count()).select_from(base_query.subquery())
    total_count = (await db.execute(count_query)).scalar() or 0

    # Fetch items
    paginated_query = (
        base_query.order_by(AuditLog.date_added.desc())
        .limit(limit)
        .offset(offset)
    )
    res = await db.execute(paginated_query)
    logs = res.scalars().all()

    return PaginatedAuditLogsResponse(
        total=total_count,
        limit=limit,
        offset=offset,
        items=[AuditLogResponse.model_validate(log) for log in logs],
    )


@router.get(
    "/{log_id}",
    response_model=AuditLogResponse,
    summary="Get audit log by ID",
    description="Retrieves full details for a single audit log entry.",
)
async def get_audit_log_by_id(
    log_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> AuditLogResponse:
    query = select(AuditLog).where(AuditLog.id == log_id)
    res = await db.execute(query)
    log = res.scalar_one_or_none()

    if log is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Audit log with ID '{log_id}' was not found.",
        )

    return AuditLogResponse.model_validate(log)
