"""Case-scoped approval to disclose the survivor's saved name for filing."""
import hashlib
import hmac
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cases.models.cases import Case, CaseStatus
from configs.auth import auth_settings
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.models.users import User

router = APIRouter(tags=["Private legal name sharing"])
path = "/cases/{case_id}/legal-name"


class LegalNameReceipt(BaseModel):
    legal_name: str | None = None
    lawyer_name: str | None = None
    confirmation_token: str | None = None
    shared: bool = False


class ConfirmLegalName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(pattern=r"^[a-f0-9]{64}$")


def profile_name(user: User) -> str:
    return " ".join(part.strip() for part in (user.first_name, user.last_name) if part and part.strip())


async def read_case(db: AsyncSession, case_id: UUID, *, lock: bool = False) -> Case:
    query = select(Case).where(Case.id == case_id, Case.status != CaseStatus.DRAFT)
    case = await db.scalar(query.with_for_update() if lock else query)
    if case is None:
        raise HTTPException(404, "Case was not found.")
    return case


def require_owner(case: Case, user: User) -> None:
    if user.role != "survivor" or user.id != case.user_id:
        raise HTTPException(404, "Case was not found.")


async def assigned_lawyer(db: AsyncSession, case: Case) -> User | None:
    if not case.lawyer_sharing_allowed or not case.assigned_lawyer_id:
        return None
    lawyer = await db.get(User, case.assigned_lawyer_id)
    if lawyer and lawyer.role == "lawyer" and lawyer.organization_key == case.organization_key:
        return lawyer
    return None


def approval_token(case: Case, name: str) -> str:
    scope = json.dumps(["legal-name:v1", str(case.id), str(case.user_id), str(case.assigned_lawyer_id),
                        case.assignment_revision, name], ensure_ascii=False)
    return hmac.new(auth_settings.secret_key.encode(), scope.encode(), hashlib.sha256).hexdigest()


async def owner_receipt(db: AsyncSession, case: Case, user: User) -> LegalNameReceipt:
    lawyer = await assigned_lawyer(db, case)
    name = profile_name(user)
    token = approval_token(case, name) if lawyer and name else None
    return LegalNameReceipt(
        legal_name=name or None,
        lawyer_name=(profile_name(lawyer) or "Assigned lawyer") if lawyer else None,
        confirmation_token=token if case.status != CaseStatus.CLOSED else None,
        shared=bool(token and hmac.compare_digest(case.legal_name_approval or "", token)),
    )


@router.get(path, response_model=LegalNameReceipt, summary="Read the private legal name sharing status")
async def get_legal_name(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    case = await read_case(db, case_id)
    if user.role == "survivor" and case.user_id == user.id:
        return await owner_receipt(db, case, user)
    if (user.role != "lawyer" or user.id != case.assigned_lawyer_id or
            user.organization_key != case.organization_key or not case.lawyer_sharing_allowed):
        raise HTTPException(404, "Case was not found.")
    if not case.legal_name_approval or not case.user_id:
        return LegalNameReceipt()
    survivor = await db.get(User, case.user_id)
    name = profile_name(survivor) if survivor and survivor.role == "survivor" else ""
    if name and hmac.compare_digest(case.legal_name_approval, approval_token(case, name)):
        return LegalNameReceipt(legal_name=name, shared=True)
    return LegalNameReceipt()


@router.put(path, response_model=LegalNameReceipt, summary="Share the approved name with the assigned lawyer")
async def share_legal_name(case_id: UUID, payload: ConfirmLegalName, response: Response,
                           db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    case = await read_case(db, case_id, lock=True)
    require_owner(case, user)
    await db.refresh(user)
    receipt = await owner_receipt(db, case, user)
    if not receipt.confirmation_token or not hmac.compare_digest(receipt.confirmation_token, payload.confirmation_token):
        raise HTTPException(409, "The saved name or assignment changed. Review the details again.")
    case.legal_name_approval = receipt.confirmation_token
    await db.commit()
    return receipt.model_copy(update={"shared": True})


@router.delete(path, response_model=LegalNameReceipt, summary="Withdraw the assigned lawyer's access to the name")
async def withdraw_legal_name(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db),
                              user: User = Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    case = await read_case(db, case_id, lock=True)
    require_owner(case, user)
    case.legal_name_approval = None
    receipt = await owner_receipt(db, case, user)
    await db.commit()
    return receipt
