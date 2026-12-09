"""Organization staff access to private knowledge base files and labelled search."""
import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError

from includes.utils.database import get_db
from library.metadata import JurisdictionLabel, search_filters
from library.models.preferences import LibraryPreferences
from library.models.references import LegalReferenceEvent
from library.provider_documents import (
    FileUpdate,
    LibraryDocument,
    LibraryDocumentsPage,
    delete_provider_document,
    find_provider_document,
    list_provider_documents,
    name_library_documents,
    reference_by_filename,
    save_document_settings,
)
from library.settings import get_library_settings
from users.authorization import is_developer
from users.dependencies import get_current_user

router = APIRouter(prefix='/library/references', tags=['Private library'])


def require_staff(user, settings):
    if is_developer(user):
        return
    if user.role != 'organisation' or user.organization_key != settings.organization_key:
        raise HTTPException(403, 'Organization staff access to this private library is required.')


class JurisdictionPreference(BaseModel):
    model_config = ConfigDict(extra='forbid')
    default_jurisdiction: JurisdictionLabel | None


@router.get('/settings', summary='Read the organization’s default jurisdiction for future uploads')
async def library_preferences(response: Response, db=Depends(get_db), user=Depends(get_current_user),
                              settings=Depends(get_library_settings)) -> JurisdictionPreference:
    require_staff(user, settings)
    preferences = await db.get(LibraryPreferences, settings.organization_key)
    response.headers['Cache-Control'] = 'private, no-store'
    return JurisdictionPreference(default_jurisdiction=preferences.default_jurisdiction if preferences else None)


@router.patch('/settings', summary='Set the organization’s default jurisdiction for future uploads')
async def save_library_preferences(payload: JurisdictionPreference, response: Response, db=Depends(get_db),
                                   user=Depends(get_current_user), settings=Depends(get_library_settings)) -> JurisdictionPreference:
    require_staff(user, settings)
    preferences = await db.get(LibraryPreferences, settings.organization_key, with_for_update=True)
    if preferences is None:
        preferences = LibraryPreferences(organization_key=settings.organization_key)
        db.add(preferences)
    preferences.default_jurisdiction = payload.default_jurisdiction
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, 'The default changed. Refresh the page and try again.') from None
    response.headers['Cache-Control'] = 'private, no-store'
    return payload


@router.get('/provider-documents', summary='List files in the private knowledge base')
async def provider_documents(
    response: Response,
    cursor: str | None = Query(default=None, min_length=1, max_length=4096),
    limit: int = Query(default=50, ge=1, le=100),
    db=Depends(get_db),
    user=Depends(get_current_user),
    settings=Depends(get_library_settings),
) -> LibraryDocumentsPage:
    require_staff(user, settings)
    response.headers['Cache-Control'] = 'private, no-store'
    page = await list_provider_documents(settings, cursor=cursor, limit=limit)
    return await name_library_documents(db, settings, page)


@router.patch('/provider-documents', summary='Save display title or use in case triage')
async def update_provider_document(
    payload: FileUpdate,
    response: Response,
    document_id: str = Query(min_length=1, max_length=512),
    db=Depends(get_db),
    user=Depends(get_current_user),
    settings=Depends(get_library_settings),
) -> LibraryDocument:
    require_staff(user, settings)
    response.headers['Cache-Control'] = 'private, no-store'
    return await save_document_settings(db, settings, document_id, payload)


@router.delete('/provider-documents', status_code=204, summary='Remove a file from the private knowledge base')
async def remove_provider_document(
    document_id: str = Query(pattern=r'^[A-Za-z0-9_=-]{1,512}$'),
    db=Depends(get_db),
    user=Depends(get_current_user),
    settings=Depends(get_library_settings),
) -> Response:
    require_staff(user, settings)
    document = await find_provider_document(settings, document_id)
    rows = (await db.scalars(reference_by_filename(settings, {document.name}).with_for_update())).all()
    await delete_provider_document(settings, document.document_id)
    for row in rows:
        row.review_status = 'removed'
        row.use_for_triage = False
        row.verified_revision, row.verified_at = None, None
        db.add(LegalReferenceEvent(reference_id=row.id, actor_id=user.id, revision=row.revision,
            action='removed_from_private_library', details={'document_id': document.document_id}))
    await db.commit()
    return Response(status_code=204, headers={'Cache-Control': 'private, no-store'})


async def search(settings, query, filters):
    if not settings.api_key.get_secret_value() or not settings.private_store_id:
        raise HTTPException(503, 'The private library is not connected.')
    try:
        async with httpx.AsyncClient(timeout=40, follow_redirects=False) as client:
            response = await client.post(settings.base_url.rstrip('/') + '/v1/vector_stores/' + settings.private_store_id + '/search',
                headers={'Authorization': 'Bearer ' + settings.api_key.get_secret_value()},
                json={'query': query, 'max_num_results': 8, 'filters': filters})
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get('data'), list): raise ValueError()
            return data['data'][:8]
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, 'The retrieval check could not finish. Please retry.') from None


class FilteredSearch(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    query: str = Field(min_length=3, max_length=1000)
    jurisdiction: str | None = Field(default=None, max_length=100)
    source_version: str | None = Field(default=None, max_length=100)
    issue_type: str | None = Field(default=None, max_length=80)


@router.post('/search', summary='Search the private library using validated legal labels')
async def filtered_search(payload: FilteredSearch, response: Response, user=Depends(get_current_user), settings=Depends(get_library_settings)):
    require_staff(user, settings)
    hits = await search(settings, payload.query, search_filters(settings.organization_key, payload.jurisdiction, payload.source_version, payload.issue_type))
    valid = []
    for hit in hits:
        attrs = hit.get('attributes', {}) if isinstance(hit, dict) else {}
        if not isinstance(attrs, dict) or attrs.get('organization_key') != settings.organization_key: continue
        if payload.jurisdiction and attrs.get('jurisdiction') != payload.jurisdiction: continue
        if payload.source_version and attrs.get('source_version') != payload.source_version: continue
        if payload.issue_type and not any(attrs.get(f'issue_{i}') == payload.issue_type.casefold() for i in range(4)): continue
        valid.append(hit)
    response.headers['Cache-Control'] = 'private, no-store'
    return {'data': valid}
