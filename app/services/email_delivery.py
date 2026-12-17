"""Send a completed report from the customer's own Gmail to the analysis recipient.

The sender is looked up from the authenticated customer, never taken from the
request. Every attempt is recorded, and it is only marked sent once Gmail
returns a message id.
"""
import json
import logging
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.models import AnalysisStatus, Customer, EmailDelivery, EmailDeliveryStatus
from app.schemas.analysis import EmailDeliveryOut
from app.services import gmail_oauth, gmail_sender
from app.services.analyses import get_owned_analysis

log = logging.getLogger(__name__)


def send_report(db: Session, customer: Customer, analysis_id: UUID, recipient_override: str | None) -> EmailDelivery:
    analysis = get_owned_analysis(db, customer.id, analysis_id)
    if analysis.status != AnalysisStatus.COMPLETED or analysis.report is None:
        raise AppError(
            409,
            "REPORT_NOT_READY",
            f"Report is not available yet (analysis status: {analysis.status.value})",
            {"analysis_status": analysis.status.value},
        )
    recipient = (recipient_override or analysis.recipient_email).lower()
    report = analysis.report
    subject = f"Competitive analysis: {analysis.company_name} vs " + " vs ".join(c["name"] for c in analysis.competitors)

    delivery = EmailDelivery(
        analysis_id=analysis.id,
        customer_id=customer.id,
        recipient_email=recipient,
        subject=subject[:300],
        status=EmailDeliveryStatus.SENDING,
    )
    db.add(delivery)
    db.commit()

    def fail(code: str, message: str, http_status: int) -> None:
        delivery.status = EmailDeliveryStatus.FAILED
        delivery.error_code = code
        delivery.error_message = message[:2000]
        db.commit()
        log.warning("analysis %s: email delivery %s failed: %s", analysis.id, delivery.id, code)
        raise AppError(
            http_status,
            code,
            message,
            {
                "analysis_status": analysis.status.value,
                "email_delivery": EmailDeliveryOut.model_validate(delivery).model_dump(mode="json"),
            },
        )

    try:
        creds = gmail_oauth.get_sender_credentials(db, customer.id)
    except gmail_oauth.GmailAuthError as exc:
        status = 409 if exc.code in ("GMAIL_NOT_CONNECTED", "GMAIL_REAUTH_REQUIRED") else 502
        fail(exc.code, exc.message, status)

    delivery.sender_email = creds.email
    delivery.gmail_connection_id = creds.connection_id
    db.commit()

    if recipient == creds.email.lower():
        fail(
            "RECIPIENT_SAME_AS_SENDER",
            "The report recipient must be a different address from the connected sender account",
            422,
        )

    message = gmail_sender.build_message(
        sender=creds.email,
        recipient=recipient,
        subject=subject,
        text=report.report_markdown,
        html=report.report_html,
        attachments=[
            (f"competitive-analysis-{analysis.id}.md", "text/markdown", report.report_markdown.encode()),
            (
                f"competitive-analysis-{analysis.id}.json",
                "application/json",
                json.dumps(report.report_json, indent=2).encode(),
            ),
        ],
    )
    result = gmail_sender.send(creds.access_token, message)
    if not result.ok:
        if result.auth_problem:
            gmail_oauth.mark_needs_reauth(db, customer.id, result.error_message or "Gmail rejected the token")
        fail(result.error_code or "GMAIL_SEND_FAILED", result.error_message or "Gmail send failed", 502)

    delivery.status = EmailDeliveryStatus.SENT
    delivery.provider_message_id = result.message_id
    delivery.sent_at = datetime.now(UTC)
    db.commit()
    log.info("analysis %s: report sent from %s to %s (gmail id %s)", analysis.id, creds.email, recipient, result.message_id)
    return delivery
