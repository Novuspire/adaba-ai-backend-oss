from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from cases.models.cases import Case, CaseDocument, CaseEvidence, Testimony
from cases.schemas import (
    CaseEvidenceResponse,
    CaseResponse,
    TestimonyResponse,
)
from includes.utils.database import get_db
from system.models.audit import AuditAction
from system.services.audit import log_audit_event
from users.dependencies import get_current_user
from users.models.users import User

router = APIRouter(prefix="/cases", tags=["Cases - Queries"])


@router.get(
    "",
    response_model=list[CaseResponse],
    summary="List all cases for the current user",
    description="Returns all cases belonging to the authenticated user ordered by submission date (or draft creation date) descending.",
)
async def list_my_cases(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[CaseResponse]:
    query = (
        select(Case)
        .where(Case.user_id == current_user.id)
        .order_by(func.coalesce(Case.submitted_at, Case.date_added).desc(), Case.date_added.desc(), Case.id)
        .options(
            selectinload(Case.testimonies).selectinload(Testimony.media),
            selectinload(Case.evidences).selectinload(CaseEvidence.media),
            selectinload(Case.documents).selectinload(CaseDocument.media),
        )
    )
    result = await db.execute(query)
    cases = result.scalars().all()

    await log_audit_event(
        db,
        action=AuditAction.LIST,
        resource_type="case",
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Listed {len(cases)} cases for user {current_user.email}",
    )
    await db.commit()

    from cases.recordings import annotate_cases
    await annotate_cases(db, cases)
    return [CaseResponse.model_validate(c) for c in cases]


@router.get(
    "/{case_id}",
    response_model=CaseResponse,
    summary="Get case details by ID",
    description="Retrieves full case details including testimonies, evidence, and documents for the authenticated owner.",
)
async def get_case_by_id(
    case_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CaseResponse:
    query = (
        select(Case)
        .where(Case.id == case_id, Case.user_id == current_user.id)
        .options(
            selectinload(Case.testimonies).selectinload(Testimony.media),
            selectinload(Case.evidences).selectinload(CaseEvidence.media),
            selectinload(Case.documents).selectinload(CaseDocument.media),
        )
    )
    result = await db.execute(query)
    case = result.scalar_one_or_none()

    if case is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Case with ID '{case_id}' was not found.",
        )

    await log_audit_event(
        db,
        action=AuditAction.RETRIEVE,
        resource_type="case",
        resource_id=case_id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Retrieved case {case.case_no}",
        details={"case_no": case.case_no},
    )
    await db.commit()

    from cases.recordings import annotate_cases
    await annotate_cases(db, [case])
    return CaseResponse.model_validate(case)


@router.get(
    "/{case_id}/evidences",
    response_model=list[CaseEvidenceResponse],
    summary="List all evidences for a case",
    description="Returns all evidence records attached to the specified case.",
)
async def list_case_evidences(
    case_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[CaseEvidenceResponse]:
    # 1. Verify case ownership
    case_res = await db.execute(
        select(Case.id).where(Case.id == case_id, Case.user_id == current_user.id)
    )
    if case_res.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Case with ID '{case_id}' was not found.",
        )

    # 2. Query evidences
    query = (
        select(CaseEvidence)
        .where(CaseEvidence.case_id == case_id)
        .order_by(CaseEvidence.date_added.asc())
        .options(selectinload(CaseEvidence.media))
    )
    res = await db.execute(query)
    evidences = res.scalars().all()

    await log_audit_event(
        db,
        action=AuditAction.LIST,
        resource_type="case_evidence",
        resource_id=case_id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Listed {len(evidences)} evidences for case {case_id}",
        details={"case_id": str(case_id)},
    )
    await db.commit()

    return [CaseEvidenceResponse.model_validate(ev) for ev in evidences]


@router.get(
    "/{case_id}/testimonies",
    response_model=list[TestimonyResponse],
    summary="List all testimonies for a case",
    description="Returns all testimony records belonging to the specified case.",
)
async def list_case_testimonies(
    case_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[TestimonyResponse]:
    case_res = await db.execute(
        select(Case.id).where(Case.id == case_id, Case.user_id == current_user.id)
    )
    if case_res.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Case with ID '{case_id}' was not found.",
        )

    query = (
        select(Testimony)
        .where(Testimony.case_id == case_id)
        .order_by(Testimony.date_added.asc())
        .options(selectinload(Testimony.media))
    )
    res = await db.execute(query)
    testimonies = res.scalars().all()

    await log_audit_event(
        db,
        action=AuditAction.LIST,
        resource_type="testimony",
        resource_id=case_id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Listed {len(testimonies)} testimonies for case {case_id}",
        details={"case_id": str(case_id)},
    )
    await db.commit()

    return [TestimonyResponse.model_validate(t) for t in testimonies]


@router.get(
    "/{case_id}/testimonies/{testimony_id}",
    response_model=TestimonyResponse,
    summary="Get testimony by ID",
    description="Retrieves details of a specific testimony belonging to the case.",
)
async def get_case_testimony(
    case_id: UUID,
    testimony_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TestimonyResponse:
    query = (
        select(Testimony)
        .join(Case, Testimony.case_id == Case.id)
        .where(
            Case.id == case_id,
            Case.user_id == current_user.id,
            Testimony.id == testimony_id,
        )
        .options(selectinload(Testimony.media))
    )
    res = await db.execute(query)
    testimony = res.scalar_one_or_none()

    if testimony is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Testimony with ID '{testimony_id}' was not found for this case.",
        )

    await log_audit_event(
        db,
        action=AuditAction.RETRIEVE,
        resource_type="testimony",
        resource_id=testimony_id,
        actor_id=current_user.id,
        actor_email=current_user.email,
        description=f"Retrieved testimony {testimony_id} from case {case_id}",
        details={"case_id": str(case_id)},
    )
    await db.commit()

    return TestimonyResponse.model_validate(testimony)
