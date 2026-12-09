from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


JurisdictionLabel = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=100, pattern=r'^[^\x00-\x1f\x7f]+$',
)]


class ReferenceDetails(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    source_title: str = Field(min_length=1, max_length=200)
    jurisdiction: JurisdictionLabel
    issue_types: list[str] = Field(min_length=1, max_length=4)
    source_version: str = Field(min_length=1, max_length=100)
    provision: str = Field(default='', max_length=200)
    source_type: Literal['law', 'judgment', 'treaty', 'guidance', 'template', 'resource'] = 'law'
    fictional: bool = False

    @field_validator('issue_types')
    @classmethod
    def valid_topics(cls, values):
        clean = list(dict.fromkeys(value.strip() for value in values))
        if any(not value or len(value) > 80 or any(ord(c) < 32 for c in value) for value in clean):
            raise ValueError('Choose readable issue labels of up to 80 characters.')
        return clean

    @field_validator('source_title', 'jurisdiction', 'source_version', 'provision')
    @classmethod
    def readable(cls, value):
        if any(ord(c) < 32 for c in value):
            raise ValueError('Use a single readable line.')
        return value


def provider_metadata(reference):
    details = ReferenceDetails.model_validate(reference.details).model_dump()
    issues = details.pop('issue_types')
    # CFA accepts ten scalar attributes. Type/fictional status remain authoritative in Adaba.
    details.pop('source_type'); details.pop('fictional')
    details.update({f'issue_{index}': value.casefold() for index, value in enumerate(issues)})
    return {**{key: value for key, value in details.items() if value != ''},
        'reference_key': f'{reference.id}:r{reference.revision}',
        'organization_key': reference.organization_key}


def search_filters(organization_key, jurisdiction=None, source_version=None, issue_type=None):
    filters = [{'equals': {'key': 'organization_key', 'value': organization_key}}]
    for key, value in [('jurisdiction', jurisdiction), ('source_version', source_version)]:
        if value: filters.append({'equals': {'key': key, 'value': value}})
    if issue_type:
        filters.append({'orAll': [{'equals': {'key': f'issue_{index}', 'value': issue_type.casefold()}} for index in range(4)]})
    return filters[0] if len(filters) == 1 else {'andAll': filters}
