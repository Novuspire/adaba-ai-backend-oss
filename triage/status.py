from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from cases.models.cases import Case
from triage.models import TriageJob
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.models.users import User

router = APIRouter(prefix="/cases", tags=["Case assessment progress"])


@router.get("/{case_id}/triage-status", summary="Read processing status for my case",
    description="The authenticated survivor sees only the latest assessment job status for "
        "their own case. This endpoint does not disclose the internal draft assessment, "
        "possible legal violations or staff notes.")
async def survivor_status(case_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await db.scalar(select(Case).where(Case.id == case_id, Case.user_id == user.id))
    if case is None:
        raise HTTPException(status_code=404, detail="Case was not found.")
    job = await db.scalar(select(TriageJob).where(TriageJob.case_id == case_id)
        .order_by(TriageJob.date_added.desc(), TriageJob.id.desc()).limit(1))
    from cases.story import story_changed_since_job
    stale = await story_changed_since_job(db, case.id, job) if job else False
    return {"case_id": case.id, "status": job.status if job and not stale else "not_requested"}
