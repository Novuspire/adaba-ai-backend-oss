"""Staff-uploaded sources eligible for case retrieval."""
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy import select

from library.metadata import provider_metadata
from library.models.references import LegalReference
from library.models.uploads import LibraryUpload


@dataclass(frozen=True)
class CatalogSource:
    jurisdiction: str
    indexed_labels: dict[str, str]
    source_type: str = 'law'


def triage_labels(reference: LegalReference) -> dict[str, str] | None:
    if reference.review_status in ('removed', 'superseded'):
        return None
    if reference.details.get('source_type') == 'template':
        return None
    try:
        expected = provider_metadata(reference)
    except ValidationError:
        return None
    return expected if reference.provider_metadata == expected else None


async def active_sources(db, settings, jurisdictions=None, *, lock=False) -> dict[str, CatalogSource]:
    query = select(LegalReference).join(LibraryUpload, LibraryUpload.id == LegalReference.upload_id).where(
        LegalReference.organization_key == settings.organization_key,
        LegalReference.store_id == settings.cfa_private_knowledge_base_id,
        LegalReference.provider_file_id.is_not(None),
        LegalReference.use_for_triage.is_(True),
        LibraryUpload.organization_key == settings.organization_key,
        LibraryUpload.store_id == settings.cfa_private_knowledge_base_id,
        LibraryUpload.status == 'accepted',
    ).order_by(LegalReference.id)
    if jurisdictions is not None and not jurisdictions:
        return {}
    if lock:
        query = query.with_for_update(read=True, of=LegalReference)
    result = {}
    for row in (await db.scalars(query)).all():
        if row.details.get('fictional') and not settings.allow_fictional_sources:
            continue
        labels = triage_labels(row)
        if labels:
            jurisdiction = row.jurisdiction_override or labels['jurisdiction']
            if jurisdictions is None or jurisdiction in jurisdictions:
                result[labels['reference_key']] = CatalogSource(jurisdiction, labels, row.details.get('source_type', 'law'))
    return result


async def catalog_jurisdictions(db, settings):
    return {source.jurisdiction for source in (await active_sources(db, settings)).values()
        if source.source_type != 'resource'}
