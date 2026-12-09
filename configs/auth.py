from secrets import token_urlsafe

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AuthSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="AUTH_",
        extra="ignore",
    )

    # JWT configuration
    secret_key: str = Field(default_factory=lambda: token_urlsafe(48))
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 60  # 1 hour
    refresh_token_expire_days: int = 30    # 30 days


    @field_validator("secret_key")
    @classmethod
    def validate_secret_key(cls, value: str) -> str:
        if not value:
            return token_urlsafe(48)
        if len(value.encode()) < 32:
            raise ValueError("Use an authentication key of at least 32 bytes.")
        return value


auth_settings = AuthSettings()
