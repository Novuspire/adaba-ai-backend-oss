from uuid import UUID
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from cases.models.cases import Case, CaseStatus
from users.models.users import User
from users.authorization import has_role


def reviewer_can_access(user: User, case: Case) -> bool:
    if case.status == CaseStatus.DRAFT or user.organization_key != case.organization_key:
        return False
    return has_role(user, "organisation") or (has_role(user, "lawyer") and case.lawyer_sharing_allowed and case.assigned_lawyer_id == user.id)


def case_can_access(user: User, case: Case) -> bool:
    return case.user_id == user.id or reviewer_can_access(user, case)


async def require_case_access(db: AsyncSession, user: User, case_id: UUID) -> Case:
    case = await db.get(Case, case_id)
    if case is None or not case_can_access(user, case):
        raise HTTPException(status_code=404, detail="Case was not found.")
    return case
