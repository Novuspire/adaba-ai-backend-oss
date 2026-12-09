from functools import lru_cache
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from urllib.parse import urlsplit

MAX_FILE = 50 * 1024 * 1024

class LibrarySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', env_prefix='LIBRARY_', extra='ignore', hide_input_in_errors=True)
    bucket: str = ''
    region: str = 'eu-north-1'
    organization_key: str = 'default'
    wake_function: str = Field(default='', validation_alias='TRIAGE_WAKE_FUNCTION')
    api_key: SecretStr = Field(default=SecretStr(''), validation_alias='CFA_SANDBOX_API_KEY')
    base_url: str = Field(default='https://gateway.sandbox.codeforafrica.org', validation_alias='CFA_SANDBOX_BASE_URL')
    private_store_id: str = Field(default='', validation_alias='CFA_PRIVATE_KNOWLEDGE_BASE_ID')
    legacy_document_titles: dict[str, dict[str, str]] = Field(default_factory=dict)
    provider_region: str = Field(default='eu-west-2', validation_alias='CFA_KNOWLEDGE_BASE_REGION')

    @model_validator(mode='after')
    def secure_origin(self):
        parts = urlsplit(self.base_url)
        if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or parts.path not in {'', '/'}:
            raise ValueError('The provider URL must be an HTTPS origin')
        return self

    @property
    def configured(self):
        return bool(self.bucket and self.private_store_id and self.api_key.get_secret_value().strip())

@lru_cache
def get_library_settings():
    return LibrarySettings()
