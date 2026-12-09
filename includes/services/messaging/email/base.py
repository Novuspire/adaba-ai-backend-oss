from abc import ABC, abstractmethod
from typing import Any, Optional

from includes.services.messaging.email.schemas import (
    EmailAttachment,
    EmailMessage,
    EmailResponse,
)


class BaseEmailService(ABC):
    """Abstract Base Class for all Email Messaging Services.

    Any email provider integration (Resend, Mailgun, SendGrid, Amazon SES, etc.)
    must inherit from this class and implement the `send` method.
    """

    def __init__(
        self,
        default_from: Optional[str] = None,
        timeout: float = 10.0,
    ) -> None:
        self.default_from = default_from
        self.timeout = timeout

    @abstractmethod
    async def send(self, message: EmailMessage) -> EmailResponse:
        """Send an email message and return a standardized EmailResponse.

        Args:
            message: Standardized EmailMessage containing recipients, subject, body, etc.

        Returns:
            EmailResponse containing success status, message_id, provider name, and error details.
        """
        pass

    async def send_simple(
        self,
        to: list[str] | str,
        subject: str,
        html: Optional[str] = None,
        text: Optional[str] = None,
        from_email: Optional[str] = None,
        cc: Optional[list[str] | str] = None,
        bcc: Optional[list[str] | str] = None,
        reply_to: Optional[str] = None,
        attachments: Optional[list[EmailAttachment]] = None,
        headers: Optional[dict[str, str]] = None,
        tags: Optional[dict[str, str]] = None,
    ) -> EmailResponse:
        """Convenience method to dispatch an email without manually constructing an EmailMessage."""
        message = EmailMessage(
            to=to,
            subject=subject,
            html=html,
            text=text,
            from_email=from_email or self.default_from,
            cc=cc,
            bcc=bcc,
            reply_to=reply_to,
            attachments=attachments or [],
            headers=headers or {},
            tags=tags or {},
        )
        return await self.send(message)

    async def close(self) -> None:
        """Lifecycle hook to gracefully close client connections."""
        pass

    async def __aenter__(self) -> "BaseEmailService":
        return self

    async def __aexit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc_val: Optional[BaseException],
        exc_tb: Optional[Any],
    ) -> None:
        await self.close()
