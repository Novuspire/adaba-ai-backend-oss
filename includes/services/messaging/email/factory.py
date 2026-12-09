from typing import Optional

from configs.email import EmailProvider, EmailSettings, email_settings
from includes.services.messaging.email.base import BaseEmailService
from includes.services.messaging.email.console import ConsoleEmailService
from includes.services.messaging.email.mailgun import MailgunEmailService
from includes.services.messaging.email.resend import ResendEmailService


def get_email_service(
    settings: Optional[EmailSettings] = None,
) -> BaseEmailService:
    """Factory function returning the configured BaseEmailService instance based on settings."""
    cfg = settings or email_settings

    if cfg.provider == EmailProvider.RESEND:
        return ResendEmailService(
            api_key=cfg.resend_api_key or "",
            default_from=cfg.default_from,
            base_url=cfg.resend_base_url,
            timeout=cfg.timeout_seconds,
        )
    elif cfg.provider == EmailProvider.MAILGUN:
        return MailgunEmailService(
            api_key=cfg.mailgun_api_key or "",
            domain=cfg.mailgun_domain or "",
            default_from=cfg.default_from,
            base_url=cfg.mailgun_base_url,
            is_eu=cfg.mailgun_is_eu,
            timeout=cfg.timeout_seconds,
        )
    else:
        return ConsoleEmailService(default_from=cfg.default_from)
