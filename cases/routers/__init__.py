from fastapi import APIRouter

from cases.routers.mutations import router as mutations_router
from cases.routers.queries import router as queries_router

from cases.consent import router as consent_router

from cases.review import router as review_router
from cases.preparation_review import router as document_review_router

from triage.status import router as status_router

from cases.reports import router as reports_router

from cases.organisation import router as organisation_router
from cases.organisation_dashboard import router as overview_router

from cases.legal import router as legal_router
from cases.legal_name import router as legal_name_router

from cases.survivor_workspace import router as survivor_workspace_router

from cases.lawyer_workspace import router as lawyer_workspace_router
from cases.timeline import router as timeline_router

from cases.story import router as story_router

from cases.timeline_suggestions import router as timeline_suggestions_router

cases_router = APIRouter()
cases_router.include_router(timeline_suggestions_router)
cases_router.include_router(story_router)
cases_router.include_router(timeline_router)
cases_router.include_router(lawyer_workspace_router)
cases_router.include_router(survivor_workspace_router)
cases_router.include_router(legal_router)
cases_router.include_router(legal_name_router)
cases_router.include_router(organisation_router)
cases_router.include_router(overview_router)
cases_router.include_router(reports_router)
cases_router.include_router(status_router)
cases_router.include_router(review_router)
cases_router.include_router(document_review_router)
cases_router.include_router(consent_router)
cases_router.include_router(queries_router)
cases_router.include_router(mutations_router)

__all__ = [
    "cases_router",
    "queries_router",
    "mutations_router",
]

from cases.recordings import router as recordings_router
cases_router.include_router(recordings_router)

from cases.transcription import router as transcription_router
cases_router.include_router(transcription_router)

from cases.progress import router as progress_router
cases_router.include_router(progress_router)

from cases.framework_review import router as framework_router
cases_router.include_router(framework_router)

from cases.intake import router as intake_router
cases_router.include_router(intake_router)
