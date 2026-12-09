from includes.services.messaging.email.base import BaseEmailService
from includes.services.messaging.email.console import ConsoleEmailService
from includes.services.messaging.email.factory import get_email_service
from includes.services.messaging.email.mailgun import MailgunEmailService
from includes.services.messaging.email.renderer import render_email
from includes.services.messaging.email.resend import ResendEmailService
from includes.services.messaging.email.schemas import (
    EmailAttachment,
    EmailMessage,
    EmailProvider,
    EmailResponse,
)
from includes.services.messaging.email.styles import EmailTheme, email_theme

__all__ = [
    "BaseEmailService",
    "ResendEmailService",
    "MailgunEmailService",
    "ConsoleEmailService",
    "EmailMessage",
    "EmailAttachment",
    "EmailResponse",
    "EmailProvider",
    "EmailTheme",
    "email_theme",
    "render_email",
    "get_email_service",
]
