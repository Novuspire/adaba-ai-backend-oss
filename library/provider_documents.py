"""File inventory for the configured private knowledge base."""
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from library.metadata import JurisdictionLabel, ReferenceDetails
from library.models.file_details import LibraryFileDetails
from library.models.references import LegalReference
from library.models.uploads import LibraryUpload
from library.settings import LibrarySettings
from library.triage_sources import triage_labels


class ProviderDocument(BaseModel):
    document_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)


class ProviderDocumentsPage(BaseModel):
    documents: list[ProviderDocument] = Field(max_length=100)
    next_cursor: str | None = Field(default=None, min_length=1, max_length=4096)


class LibraryDocument(ProviderDocument):
    display_title: str | None
    use_for_triage: bool | None = None
    source_details: ReferenceDetails | None = None
    jurisdiction_override: str | None = None


class LibraryDocumentsPage(BaseModel):
    documents: list[LibraryDocument]
    next_cursor: str | None


class FileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    display_title: str | None = Field(default=None, min_length=1, max_length=200)
    use_for_triage: bool | None = Field(default=None, strict=True)
    jurisdiction_override: JurisdictionLabel | None = None

    @model_validator(mode="after")
    def requested_change(self):
        if not self.model_fields_set or ("use_for_triage" in self.model_fields_set and self.use_for_triage is None):
            raise ValueError("Choose a file setting to change.")
        return self


def provider_location(settings: LibrarySettings) -> tuple[str, dict[str, str]]:
    key = settings.api_key.get_secret_value().strip()
    if not key or not settings.private_store_id:
        raise HTTPException(503, "The private library is not connected.")
    store = quote(settings.private_store_id, safe="")
    return (
        f"{settings.base_url.rstrip('/')}/v1/knowledge-bases/{store}/documents",
        {"x-litellm-api-key": f"Bearer {key}"},
    )


async def list_provider_documents(
    settings: LibrarySettings, *, cursor: str | None, limit: int
) -> ProviderDocumentsPage:
    url, headers = provider_location(settings)
    params = {"limit": str(limit)}
    if cursor is not None:
        params["cursor"] = cursor

    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            result = await client.get(url, headers=headers, params=params)
            result.raise_for_status()
            return ProviderDocumentsPage.model_validate_json(result.content)
    except (httpx.HTTPError, ValidationError):
        raise HTTPException(502, "Could not load the private library files. Try again.") from None


async def find_provider_document(settings: LibrarySettings, document_id: str) -> ProviderDocument:
    cursor = None
    seen = set()
    while cursor not in seen:
        seen.add(cursor)
        page = await list_provider_documents(settings, cursor=cursor, limit=100)
        for document in page.documents:
            if document.document_id == document_id:
                return document
        cursor = page.next_cursor
        if cursor is None:
            raise HTTPException(404, "The file is no longer in the private library.")
    raise HTTPException(502, "Could not verify the file in the private library. Try again.")


async def delete_provider_document(settings: LibrarySettings, document_id: str) -> None:
    url, headers = provider_location(settings)
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
            result = await client.delete(f"{url}/{quote(document_id, safe='')}", headers=headers)
            result.raise_for_status()
            receipt = result.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "The provider did not confirm deletion. Refresh the file list before retrying.") from None
    if not isinstance(receipt, dict) or receipt.get("document_id") != document_id or receipt.get("source_deleted") is not True:
        raise HTTPException(502, "The provider did not confirm deletion. Refresh the file list before retrying.")


def reference_by_filename(settings: LibrarySettings, names: set[str]):
    file_id = LegalReference.provider_file_id
    return select(LegalReference).where(
        LegalReference.organization_key == settings.organization_key,
        LegalReference.store_id == settings.private_store_id,
        or_(file_id.in_(names), *(file_id.endswith(f"/{name}", autoescape=True) for name in sorted(names))),
    ).order_by(LegalReference.date_added, LegalReference.id)


def references_with_upload_status(settings: LibrarySettings, names: set[str]):
    return reference_by_filename(settings, names).add_columns(LibraryUpload.status).outerjoin(
        LibraryUpload, LegalReference.upload_id == LibraryUpload.id,
    )


async def name_library_documents(
    db: AsyncSession, settings: LibrarySettings, page: ProviderDocumentsPage
) -> LibraryDocumentsPage:
    names = {document.name for document in page.documents}
    titles = dict(settings.legacy_document_titles.get(settings.private_store_id, {}))
    triage = {}
    references = {}
    overrides = {}
    if names:
        rows = await db.execute(references_with_upload_status(settings, names))
        for row, upload_status in rows:
            basename = row.provider_file_id.rsplit("/", 1)[-1]
            title = row.details.get("source_title")
            if isinstance(title, str) and title.strip():
                titles[basename] = title.strip()
            if upload_status == "accepted" and triage_labels(row):
                triage[basename] = triage.get(basename, False) or row.use_for_triage
                references[basename] = row
            else:
                references.setdefault(basename, row)
        overrides = {row.document_id: row for row in (await db.scalars(select(LibraryFileDetails).where(
            LibraryFileDetails.organization_key == settings.organization_key,
            LibraryFileDetails.store_id == settings.private_store_id,
            LibraryFileDetails.document_id.in_([document.document_id for document in page.documents]),
        ))).all()}

    documents = []
    for document in page.documents:
        override = overrides.get(document.document_id)
        reference = references.get(document.name)
        details = None
        if reference is not None:
            try:
                details = ReferenceDetails.model_validate(reference.details)
            except ValidationError:
                pass
        documents.append(LibraryDocument(
            **document.model_dump(),
            display_title=(override.display_title if override else None) or titles.get(document.name) or None,
            use_for_triage=triage.get(document.name),
            source_details=details,
            jurisdiction_override=reference.jurisdiction_override if reference else None,
        ))
    return LibraryDocumentsPage(documents=documents, next_cursor=page.next_cursor)


async def save_document_settings(
    db: AsyncSession, settings: LibrarySettings, document_id: str, payload: FileUpdate
) -> LibraryDocument:
    document = await find_provider_document(settings, document_id)
    change_jurisdiction = "jurisdiction_override" in payload.model_fields_set
    if payload.use_for_triage is not None or change_jurisdiction:
        rows = (await db.execute(references_with_upload_status(settings, {document.name})
            .where(LegalReference.review_status.not_in(("removed", "superseded")))
            .with_for_update(of=LegalReference))).all()
        if change_jurisdiction and not rows:
            raise HTTPException(409, "Add the document's source details before editing its jurisdiction.")
        if payload.use_for_triage is not None:
            eligible = [row for row, status in rows if status == "accepted" and triage_labels(row)]
            if not eligible:
                raise HTTPException(409, "Case triage requires an indexed file with verified source details.")
            for row in eligible:
                row.use_for_triage = payload.use_for_triage
        if change_jurisdiction:
            for row, _ in rows:
                row.jurisdiction_override = payload.jurisdiction_override
    if "display_title" in payload.model_fields_set:
        key = (settings.organization_key, settings.private_store_id, document_id)
        details = await db.get(LibraryFileDetails, key, with_for_update=True)
        if details is None:
            details = LibraryFileDetails(organization_key=key[0], store_id=key[1], document_id=key[2])
            db.add(details)
        details.display_title = payload.display_title
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "File settings changed while you were editing. Refresh and try again.") from None
    page = await name_library_documents(db, settings, ProviderDocumentsPage(documents=[document]))
    return page.documents[0]
