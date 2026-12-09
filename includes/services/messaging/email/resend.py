from typing import Any, Optional
import httpx

from includes.services.messaging.email.base import BaseEmailService
from includes.services.messaging.email.schemas import EmailMessage, EmailResponse


class ResendEmailService(BaseEmailService):
    """Resend Email Messaging Service Implementation."""

    def __init__(
        self,
        api_key: str,
        default_from: Optional[str] = None,
        base_url: str = "https://api.resend.com",
        timeout: float = 10.0,
    ) -> None:
        super().__init__(default_from=default_from, timeout=timeout)
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self._client: Optional[httpx.AsyncClient] = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=self.timeout,
            )
        return self._client

    async def send(self, message: EmailMessage) -> EmailResponse:
        from_addr = message.from_email or self.default_from
        if not from_addr:
            return EmailResponse(
                success=False,
                provider="resend",
                error="No sender ('from') email address provided or configured.",
            )

        payload: dict[str, Any] = {
            "from": from_addr,
            "to": message.recipients,
            "subject": message.subject,
        }

        if message.html:
            payload["html"] = message.html
        if message.text:
            payload["text"] = message.text
        if message.cc_recipients:
            payload["cc"] = message.cc_recipients
        if message.bcc_recipients:
            payload["bcc"] = message.bcc_recipients
        if message.reply_to:
            payload["reply_to"] = message.reply_to
        if message.headers:
            payload["headers"] = message.headers
        if message.tags:
            payload["tags"] = [
                {"name": k, "value": str(v)} for k, v in message.tags.items()
            ]

        if message.attachments:
            payload["attachments"] = [
                {
                    "filename": att.filename,
                    "content": att.to_base64(),
                }
                for att in message.attachments
            ]

        client = self._get_client()
        try:
            response = await client.post("/emails", json=payload)
            data: dict[str, Any] = response.json() if response.content else {}

            if response.is_success:
                return EmailResponse(
                    success=True,
                    provider="resend",
                    message_id=data.get("id"),
                    raw_response=data,
                )
            else:
                error_msg = (
                    data.get("message")
                    or f"HTTP {response.status_code}: {response.text}"
                )
                return EmailResponse(
                    success=False,
                    provider="resend",
                    error=error_msg,
                    raw_response=data,
                )
        except Exception as e:
            return EmailResponse(
                success=False,
                provider="resend",
                error=str(e),
            )

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None
