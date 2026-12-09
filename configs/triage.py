from functools import lru_cache
from typing import Literal
from uuid import UUID
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from cases.preparation import AffidavitTemplate


class ApprovedCfaPassage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: str = Field(min_length=1, max_length=200)
    passage_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    title: str = Field(min_length=1, max_length=200)
    source_version: str = Field(min_length=1, max_length=100)
    jurisdiction: str = Field(min_length=1, max_length=100)
    issue_type: str = ""
    provision: str = ""
    approval_reference: str = ""
    fictional: bool = False
    reference_id: str | None = None
    metadata_revision: int | None = None
    reference_metadata: dict[str, str | int | bool] = Field(default_factory=dict)


class TriageSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="TRIAGE_", extra="ignore", populate_by_name=True, hide_input_in_errors=True)
    enabled: bool = False
    provider: Literal["bedrock", "cfa"] = "cfa"
    # Deprecated: accepted for old deployments but no longer gates case processing.
    allowed_user_ids: set[UUID] = Field(default_factory=set, exclude=True)
    region: str = "eu-north-1"
    model_id: str = "eu.amazon.nova-lite-v1:0"
    knowledge_base_id: str = ""
    source_s3_prefix: str = ""
    library_id: str = ""
    library_version: str = ""
    available_jurisdictions: list[str] = Field(default_factory=list)
    cfa_api_key: SecretStr = Field(default=SecretStr(""), validation_alias="CFA_SANDBOX_API_KEY")
    cfa_base_url: str = Field(default="https://gateway.sandbox.codeforafrica.org", validation_alias="CFA_SANDBOX_BASE_URL")
    cfa_private_knowledge_base_id: str = Field(default="", validation_alias="CFA_PRIVATE_KNOWLEDGE_BASE_ID")
    cfa_shared_knowledge_base_id: str = Field(default="", validation_alias="CFA_SHARED_KNOWLEDGE_BASE_ID")
    cfa_model_id: str = "bedrock-amazon-nova-lite-v1-0"
    approved_cfa_passages: list[ApprovedCfaPassage] = Field(default_factory=list)
    allow_fictional_sources: bool = False
    fictional_reports_only: bool = True
    approved_affidavit_templates: list[AffidavitTemplate] = Field(default_factory=list)
    affidavit_fallback_enabled: bool = True
    organization_key: str = "default"
    max_attempts: int = Field(default=3, ge=1, le=5)
    lease_seconds: int = Field(default=600, ge=300, le=1800)
    # Worker Lambda name or ARN started after a job commits. Empty keeps the polling worker.
    wake_function: str = ""
    max_input_chars: int = Field(default=30000, ge=1000, le=100000)

    @model_validator(mode="after")
    def complete(self):
        gateway = urlsplit(self.cfa_base_url)
        if gateway.scheme != "https" or not gateway.hostname or gateway.username or gateway.password or gateway.query or gateway.fragment or gateway.path not in {"", "/"}:
            raise ValueError("The provider base URL must be an HTTPS origin without credentials, a path or query")
        if self.enabled and (not self.library_id or not self.library_version):
            raise ValueError("Enabled triage requires a configured legal library")
        if self.enabled and self.provider == "bedrock" and (not self.knowledge_base_id or
            not self.source_s3_prefix.startswith("s3://") or not self.source_s3_prefix.endswith("/")):
            raise ValueError("Bedrock triage requires its knowledge base and approved source prefix")
        if self.enabled and self.provider == "cfa" and (not self.cfa_api_key.get_secret_value().strip() or
            not self.cfa_private_knowledge_base_id.strip() or
            self.cfa_private_knowledge_base_id == self.cfa_shared_knowledge_base_id):
            raise ValueError("Code for Africa triage requires a server key and private knowledge base")
        return self


@lru_cache
def get_triage_settings():
    return TriageSettings()
