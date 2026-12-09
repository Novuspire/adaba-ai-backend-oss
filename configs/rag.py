from functools import lru_cache
import re
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class RagSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_prefix="RAG_", extra="ignore"
    )

    enabled: bool = False
    region: str = "eu-north-1"
    knowledge_base_id: str = ""
    source_s3_prefix: str = ""
    allowed_user_ids: set[UUID] = Field(default_factory=set)
    max_results: int = Field(default=5, ge=1, le=10)

    @model_validator(mode="after")
    def validate_enabled_configuration(self) -> "RagSettings":
        if self.enabled:
            if not re.fullmatch(r"[A-Za-z0-9]{10}", self.knowledge_base_id):
                raise ValueError("RAG_KNOWLEDGE_BASE_ID must be a 10-character ID")
            source = urlsplit(self.source_s3_prefix)
            if (
                source.scheme != "s3"
                or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", source.netloc)
                or not source.path.endswith("/")
                or source.query
                or source.fragment
            ):
                raise ValueError("RAG_SOURCE_S3_PREFIX must be an S3 bucket or prefix ending in /")
            if not self.allowed_user_ids:
                raise ValueError("RAG_ALLOWED_USER_IDS must contain at least one pilot user UUID")
        return self


@lru_cache
def get_rag_settings() -> RagSettings:
    return RagSettings()
