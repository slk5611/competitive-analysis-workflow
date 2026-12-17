from typing import Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Query, status
from fastapi.responses import HTMLResponse, PlainTextResponse

from app.api.deps import DB, CurrentCustomer
from app.core.errors import AppError
from app.schemas.analysis import (
    AnalysisCreate,
    AnalysisOut,
    AnalysisSummary,
    EmailDeliveryOut,
    ReportOut,
    SendEmailRequest,
)
from app.services import analyses as svc
from app.services import email_delivery

router = APIRouter(prefix="/analyses", tags=["analyses"])


@router.post("", response_model=AnalysisOut, status_code=status.HTTP_202_ACCEPTED)
def create_analysis(data: AnalysisCreate, customer: CurrentCustomer, db: DB, background: BackgroundTasks):
    """Create an analysis and trigger the n8n workflow in the background."""
    analysis, run = svc.create_analysis(db, customer, data)
    background.add_task(svc.dispatch_run, run.id)
    return svc.to_out(analysis)


@router.get("", response_model=list[AnalysisSummary])
def list_analyses(customer: CurrentCustomer, db: DB, limit: int = Query(default=50, ge=1, le=200)):
    return [svc.to_summary(a) for a in svc.list_owned_analyses(db, customer.id, limit)]


@router.get("/{analysis_id}", response_model=AnalysisOut)
def get_analysis(analysis_id: UUID, customer: CurrentCustomer, db: DB):
    analysis = svc.get_owned_analysis(db, customer.id, analysis_id)
    svc.reconcile_if_stale(db, analysis)
    return svc.to_out(analysis)


@router.post("/{analysis_id}/retry", response_model=AnalysisOut, status_code=status.HTTP_202_ACCEPTED)
def retry(analysis_id: UUID, customer: CurrentCustomer, db: DB, background: BackgroundTasks):
    analysis, run = svc.retry_analysis(db, customer, analysis_id)
    background.add_task(svc.dispatch_run, run.id)
    return svc.to_out(analysis)


@router.get("/{analysis_id}/report", response_model=ReportOut)
def get_report(
    analysis_id: UUID,
    customer: CurrentCustomer,
    db: DB,
    format: Literal["json", "markdown", "html"] = "json",
):
    """Return the report as JSON (default), Markdown or HTML."""
    analysis = svc.get_owned_analysis(db, customer.id, analysis_id)
    report = analysis.report
    if report is None:
        raise AppError(
            409 if analysis.status.value != "failed" else 404,
            "REPORT_NOT_READY" if analysis.status.value != "failed" else "REPORT_NOT_AVAILABLE",
            f"No report available (analysis status: {analysis.status.value})",
            {"analysis_status": analysis.status.value, "error_code": analysis.error_code},
        )
    if format == "markdown":
        return PlainTextResponse(report.report_markdown, media_type="text/markdown; charset=utf-8")
    if format == "html":
        return HTMLResponse(report.report_html)
    return ReportOut(
        analysis_id=analysis.id,
        report_id=report.id,
        format="json",
        created_at=report.created_at,
        llm_provider=report.llm_provider,
        llm_model=report.llm_model,
        report=report.report_json,
        markdown=report.report_markdown,
    )


@router.post("/{analysis_id}/send-email", response_model=EmailDeliveryOut, status_code=status.HTTP_201_CREATED)
def send_email(analysis_id: UUID, customer: CurrentCustomer, db: DB, body: SendEmailRequest | None = None):
    """Send the report from the customer's connected Gmail. Returns 201 only once Gmail accepts it."""
    delivery = email_delivery.send_report(db, customer, analysis_id, body.recipient_email if body else None)
    return delivery


@router.get("/{analysis_id}/email-deliveries", response_model=list[EmailDeliveryOut])
def list_deliveries(analysis_id: UUID, customer: CurrentCustomer, db: DB):
    analysis = svc.get_owned_analysis(db, customer.id, analysis_id)
    return analysis.email_deliveries

