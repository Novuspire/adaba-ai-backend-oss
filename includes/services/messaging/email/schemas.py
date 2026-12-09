import base64
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Optional


class EmailProvider(StrEnum):
    RESEND = "resend"
    MAILGUN = "mailgun"
    CONSOLE = "console"


@dataclass
class EmailAttachment:
    """Represents a file attachment for an email."""

    filename: str
    content: bytes
    content_type: Optional[str] = None

    def to_base64(self) -> str:
        """Returns the base64-encoded string of the attachment content."""
        return base64.b64encode(self.content).decode("utf-8")


@dataclass
class EmailMessage:
    """Standardized email message representation across providers."""

    to: list[str] | str
    subject: str
    html: Optional[str] = None
    text: Optional[str] = None
    from_email: Optional[str] = None
    cc: Optional[list[str] | str] = None
    bcc: Optional[list[str] | str] = None
    reply_to: Optional[str] = None
    attachments: list[EmailAttachment] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)
    tags: dict[str, str] = field(default_factory=dict)

    @property
    def recipients(self) -> list[str]:
        if isinstance(self.to, str):
            return [self.to]
        return list(self.to)

    @property
    def cc_recipients(self) -> list[str]:
        if not self.cc:
            return []
        if isinstance(self.cc, str):
            return [self.cc]
        return list(self.cc)

    @property
    def bcc_recipients(self) -> list[str]:
        if not self.bcc:
            return []
        if isinstance(self.bcc, str):
            return [self.bcc]
        return list(self.bcc)


@dataclass
class EmailResponse:
    """Standardized response returned by all email messaging services."""

    success: bool
    provider: str
    message_id: Optional[str] = None
    error: Optional[str] = None
    raw_response: Optional[dict[str, Any]] = None
