from fastapi import APIRouter, Depends, HTTPException, Response
from starlette.concurrency import run_in_threadpool

from configs.rag import RagSettings, get_rag_settings
from rag.schemas import RetrievalRequest, RetrievalResponse
from rag.service import RetrievalUnavailable, retrieve_sources
from users.dependencies import get_current_user
from users.models.users import User

router = APIRouter(prefix="/rag", tags=["Reference retrieval"])


def require_pilot_access(
    current_user: User = Depends(get_current_user),
    settings: RagSettings = Depends(get_rag_settings),
) -> RagSettings:
    if not settings.enabled:
        raise HTTPException(status_code=503, detail="Reference search is not enabled.")
    if current_user.id not in settings.allowed_user_ids:
        raise HTTPException(status_code=403, detail="Reference search is not available for this account.")
    return settings


@router.post(
    "/retrieve",
    response_model=RetrievalResponse,
    summary="Retrieve reference passages for a pilot user",
    description=(
        "Searches the configured reference library. Returns source passages, not "
        "generated legal advice. During the development pilot, use fictional queries only."
    ),
    responses={403: {"description": "User is not in the pilot"}, 503: {"description": "Search unavailable"}},
)
async def retrieve(
    request: RetrievalRequest,
    response: Response,
    settings: RagSettings = Depends(require_pilot_access),
) -> RetrievalResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        return await run_in_threadpool(retrieve_sources, request.query, settings)
    except RetrievalUnavailable:
        raise HTTPException(
            status_code=503,
            detail="Reference search is temporarily unavailable.",
            headers={"Cache-Control": "no-store"},
        ) from None
