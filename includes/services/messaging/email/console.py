import logging
import uuid
from typing import Optional

from includes.services.messaging.email.base import BaseEmailService
from includes.services.messaging.email.schemas import EmailMessage, EmailResponse

logger = logging.getLogger("email.console")


class ConsoleEmailService(BaseEmailService):
    """Console Email Messaging Service.

    Logs emails to stdout / logger for development and local testing.
    """

    def __init__(self, default_from: Optional[str] = None) -> None:
        super().__init__(default_from=default_from)

    async def send(self, message: EmailMessage) -> EmailResponse:
        from_addr = message.from_email or self.default_from or "noreply@example.invalid"
        msg_id = f"console-{uuid.uuid4()}"

        logger.info(
            "=== [ConsoleEmailService] Sending Email ===\n"
            f"Message ID: {msg_id}\n"
            f"From: {from_addr}\n"
            f"To: {message.recipients}\n"
            f"Subject: {message.subject}\n"
            f"Text: {message.text or '(None)'}\n"
            f"HTML: {message.html or '(None)'}\n"
            f"Attachments: {[att.filename for att in message.attachments]}\n"
            "==========================================="
        )

        return EmailResponse(
            success=True,
            provider="console",
            message_id=msg_id,
            raw_response={"status": "logged_to_console"},
        )
