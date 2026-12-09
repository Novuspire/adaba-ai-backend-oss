from enum import StrEnum
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class EmailProvider(StrEnum):
    RESEND = "resend"
    MAILGUN = "mailgun"
    CONSOLE = "console"


class EmailSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="EMAIL_",
        extra="ignore",
    )

    # Active provider selection (e.g. resend, mailgun, console)
    provider: EmailProvider = EmailProvider.CONSOLE

    # Email branding is independent of the accented application display name.
    brand_name: str = "Justice Intake"

    # Default sender address
    default_from: str = "noreply@example.invalid"
    reply_to: Optional[str] = None
    case_notifications_enabled: bool = True

    # Resend API configuration
    resend_api_key: Optional[str] = None
    resend_base_url: str = "https://api.resend.com"

    # Mailgun API configuration
    mailgun_api_key: Optional[str] = None
    mailgun_domain: Optional[str] = None
    mailgun_base_url: str = "https://api.mailgun.net/v3"
    mailgun_is_eu: bool = False

    # HTTP client timeout in seconds
    timeout_seconds: float = 10.0


email_settings = EmailSettings()
