from typing import Any, Optional
import httpx

from includes.services.messaging.email.base import BaseEmailService
from includes.services.messaging.email.schemas import EmailMessage, EmailResponse


class MailgunEmailService(BaseEmailService):
    """Mailgun Email Messaging Service Implementation."""

    def __init__(
        self,
        api_key: str,
        domain: str,
        default_from: Optional[str] = None,
        base_url: str = "https://api.mailgun.net/v3",
        is_eu: bool = False,
        timeout: float = 10.0,
    ) -> None:
        super().__init__(default_from=default_from, timeout=timeout)
        self.api_key = api_key
        self.domain = domain
        self.is_eu = is_eu
        if is_eu and "eu.mailgun.net" not in base_url:
            self.base_url = "https://api.eu.mailgun.net/v3"
        else:
            self.base_url = base_url.rstrip("/")
        self._client: Optional[httpx.AsyncClient] = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                auth=("api", self.api_key),
                timeout=self.timeout,
            )
        return self._client

    async def send(self, message: EmailMessage) -> EmailResponse:
        from_addr = message.from_email or self.default_from
        if not from_addr:
            return EmailResponse(
                success=False,
                provider="mailgun",
                error="No sender ('from') email address provided or configured.",
            )

        data: list[tuple[str, str]] = [
            ("from", from_addr),
            ("subject", message.subject),
        ]

        for to in message.recipients:
            data.append(("to", to))

        for cc in message.cc_recipients:
            data.append(("cc", cc))

        for bcc in message.bcc_recipients:
            data.append(("bcc", bcc))

        if message.text:
            data.append(("text", message.text))
        if message.html:
            data.append(("html", message.html))
        if message.reply_to:
            data.append(("h:Reply-To", message.reply_to))

        for k, v in message.headers.items():
            data.append((f"h:{k}", v))

        for k, v in message.tags.items():
            data.append(("o:tag", f"{k}:{v}"))

        files: list[tuple[str, tuple[str, bytes, str]]] = []
        if message.attachments:
            for att in message.attachments:
                content_type = att.content_type or "application/octet-stream"
                files.append(
                    ("attachment", (att.filename, att.content, content_type))
                )

        client = self._get_client()
        url = f"/{self.domain}/messages"

        try:
            if files:
                response = await client.post(url, data=data, files=files)
            else:
                response = await client.post(url, data=data)

            res_data: dict[str, Any] = response.json() if response.content else {}

            if response.is_success:
                return EmailResponse(
                    success=True,
                    provider="mailgun",
                    message_id=res_data.get("id"),
                    raw_response=res_data,
                )
            else:
                error_msg = (
                    res_data.get("message")
                    or f"HTTP {response.status_code}: {response.text}"
                )
                return EmailResponse(
                    success=False,
                    provider="mailgun",
                    error=error_msg,
                    raw_response=res_data,
                )
        except Exception as e:
            return EmailResponse(
                success=False,
                provider="mailgun",
                error=str(e),
            )

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None
