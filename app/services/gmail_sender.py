"""Send a MIME message through the Gmail API."""
import base64
import json
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import httpx

GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


@dataclass
class SendResult:
    ok: bool
    message_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    auth_problem: bool = False


def build_message(
    *, sender: str, recipient: str, subject: str, text: str, html: str, attachments: list[tuple[str, str, bytes]]
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr(("Competitive Analysis", sender))
    msg["To"] = recipient
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    for filename, mimetype, data in attachments:
        maintype, subtype = mimetype.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg


def send(access_token: str, message: EmailMessage) -> SendResult:
    """ok is True only when Gmail returns a message id."""
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
    try:
        resp = httpx.post(
            GMAIL_SEND_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            json={"raw": raw},
            timeout=30,
        )
    except httpx.HTTPError as exc:
        return SendResult(False, error_code="GMAIL_UNREACHABLE", error_message=f"Could not reach Gmail: {exc.__class__.__name__}")

    try:
        body = resp.json()
    except (ValueError, json.JSONDecodeError):
        body = {}
    if resp.status_code == 200 and body.get("id"):
        return SendResult(True, message_id=body["id"])

    err = body.get("error") if isinstance(body, dict) else None
    detail = err.get("message") if isinstance(err, dict) else resp.text[:300]
    if resp.status_code in (401, 403):
        return SendResult(
            False,
            error_code="GMAIL_AUTH_FAILED",
            error_message=f"Gmail refused the request ({resp.status_code}): {detail}",
            auth_problem=resp.status_code == 401,
        )
    return SendResult(False, error_code="GMAIL_SEND_REJECTED", error_message=f"Gmail rejected the message ({resp.status_code}): {detail}")
