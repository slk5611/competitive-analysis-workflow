"""Analysis lifecycle: create, trigger the n8n workflow, apply callbacks, store the report.

Status: queued -> running -> completed | failed. Updates come from signed n8n
callbacks, with polling of the n8n API and a timeout as fallbacks.
"""
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.errors import AppError
from app.models import (
    Analysis,
    AnalysisStatus,
    Customer,
    EmailDelivery,
    Report,
    WorkflowRun,
    WorkflowRunStatus,
)
from app.schemas.analysis import (
    AnalysisCreate,
    AnalysisOut,
    AnalysisSummary,
    EmailDeliveryOut,
    ErrorInfo,
    WorkflowRunOut,
)
from app.schemas.callback import N8nCallback
from app.schemas.report import ReportContent, enforce_grounding
from app.services import n8n_client
from app.services.report_renderer import render_html, render_markdown

log = logging.getLogger(__name__)

TERMINAL = {AnalysisStatus.COMPLETED, AnalysisStatus.FAILED}


def _now() -> datetime:
    return datetime.now(UTC)


def get_owned_analysis(db: Session, customer_id: UUID, analysis_id: UUID, *, lock: bool = False) -> Analysis:
    """Return the analysis if this customer owns it, otherwise 404."""
    stmt = select(Analysis).where(Analysis.id == analysis_id, Analysis.customer_id == customer_id)
    if lock:
        stmt = stmt.with_for_update()
    analysis = db.scalar(stmt)
    if analysis is None:
        raise AppError(404, "ANALYSIS_NOT_FOUND", "Analysis not found")
    return analysis


def list_owned_analyses(db: Session, customer_id: UUID, limit: int = 50) -> list[Analysis]:
    stmt = (
        select(Analysis)
        .where(Analysis.customer_id == customer_id)
        .order_by(Analysis.created_at.desc())
        .limit(limit)
    )
    return list(db.scalars(stmt))


def create_analysis(db: Session, customer: Customer, data: AnalysisCreate) -> tuple[Analysis, WorkflowRun]:
    analysis = Analysis(
        customer_id=customer.id,
        status=AnalysisStatus.QUEUED,
        company_name=data.company.name.strip(),
        company_website=str(data.company.website) if data.company.website else None,
        company_description=(data.company.description or "").strip() or None,
        competitors=[{"name": c.name.strip(), "website": str(c.website)} for c in data.competitors],
        priorities=list(data.priorities),
        recipient_email=str(data.recipient_email).lower(),
        progress="Queued",
    )
    db.add(analysis)
    db.flush()
    run = WorkflowRun(analysis_id=analysis.id, attempt=1)
    db.add(run)
    db.commit()
    return analysis, run


def retry_analysis(db: Session, customer: Customer, analysis_id: UUID) -> tuple[Analysis, WorkflowRun]:
    analysis = get_owned_analysis(db, customer.id, analysis_id, lock=True)
    if analysis.status != AnalysisStatus.FAILED:
        raise AppError(409, "ANALYSIS_NOT_RETRYABLE", f"Only failed analyses can be retried (status: {analysis.status.value})")
    attempt = max((r.attempt for r in analysis.workflow_runs), default=0) + 1
    run = WorkflowRun(analysis_id=analysis.id, attempt=attempt)
    analysis.status = AnalysisStatus.QUEUED
    analysis.error_code = analysis.error_message = None
    analysis.completed_at = None
    analysis.progress = f"Queued (attempt {attempt})"
    db.add(run)
    db.commit()
    db.refresh(analysis)
    return analysis, run


def build_workflow_payload(analysis: Analysis, run: WorkflowRun) -> dict:
    """Job sent to n8n. It has no customer id, email addresses or credentials."""
    s = get_settings()
    company = {"name": analysis.company_name, "website": analysis.company_website, "description": analysis.company_description}
    return {
        "analysis_id": str(analysis.id),
        "run_id": str(run.id),
        "attempt": run.attempt,
        "company": company,
        "competitors": analysis.competitors,
        "priorities": analysis.priorities or [],
        "callback_path": "/internal/n8n/callback",
        "requested_at": _now().isoformat(),
        "app_env": s.app_env,
    }


def dispatch_run(run_id: UUID) -> None:
    """Trigger n8n for a run (background task, own DB session)."""
    db = SessionLocal()
    try:
        run = db.get(WorkflowRun, run_id)
        if run is None:
            return
        analysis = db.get(Analysis, run.analysis_id)
        payload = build_workflow_payload(analysis, run)
        try:
            result = n8n_client.trigger_workflow(payload)
        except n8n_client.N8nTriggerError as exc:
            log.error("analysis %s: n8n trigger failed: %s", analysis.id, exc.code)
            analysis = db.scalar(select(Analysis).where(Analysis.id == run.analysis_id).with_for_update())
            run = db.get(WorkflowRun, run_id)
            _fail(analysis, run, exc.code, exc.message)
            db.commit()
            return

        analysis = db.scalar(select(Analysis).where(Analysis.id == run.analysis_id).with_for_update())
        run = db.get(WorkflowRun, run_id)
        run.n8n_execution_id = run.n8n_execution_id or result.execution_id
        if run.status == WorkflowRunStatus.TRIGGERING:
            run.status = WorkflowRunStatus.ACCEPTED
        if analysis.status == AnalysisStatus.QUEUED:
            analysis.status = AnalysisStatus.RUNNING
            analysis.started_at = analysis.started_at or _now()
            analysis.progress = "Workflow accepted by n8n"
        db.commit()
        log.info("analysis %s: n8n accepted run %s (execution %s)", analysis.id, run.id, run.n8n_execution_id)
    finally:
        db.close()


def _fail(analysis: Analysis, run: WorkflowRun | None, code: str, message: str) -> None:
    analysis.status = AnalysisStatus.FAILED
    analysis.error_code = code
    analysis.error_message = message[:2000]
    analysis.completed_at = _now()
    analysis.progress = "Failed"
    if run is not None:
        run.status = WorkflowRunStatus.FAILED
        run.error_code = code
        run.error_message = message[:2000]
        run.finished_at = _now()


# A malformed LLM answer is usually a one-off, so it gets one automatic retry.
AUTO_RETRY_CODES = frozenset({"LLM_OUTPUT_INVALID", "REPORT_INVALID"})


def _fail_or_auto_retry(db: Session, analysis: Analysis, run: WorkflowRun, code: str, message: str) -> str:
    """Fail the run, or start one new attempt for a malformed LLM answer (never twice in a row)."""
    previous = next((r for r in analysis.workflow_runs if r.attempt == run.attempt - 1), None)
    if code not in AUTO_RETRY_CODES or (previous is not None and previous.error_code in AUTO_RETRY_CODES):
        _fail(analysis, run, code, message)
        return "failed"
    run.status = WorkflowRunStatus.FAILED
    run.error_code, run.error_message, run.finished_at = code, message[:2000], _now()
    new_run = WorkflowRun(analysis_id=analysis.id, attempt=run.attempt + 1)
    db.add(new_run)
    analysis.status = AnalysisStatus.QUEUED
    analysis.progress = f"AI answer was unreadable ({code}); retrying automatically (attempt {new_run.attempt})"
    log.warning("analysis %s: %s on attempt %s, auto-retrying", analysis.id, code, run.attempt)
    return "auto_retry"


def latest_run_id(db: Session, analysis_id: UUID) -> UUID:
    return db.scalar(
        select(WorkflowRun.id).where(WorkflowRun.analysis_id == analysis_id).order_by(WorkflowRun.attempt.desc()).limit(1)
    )


def apply_callback(db: Session, cb: N8nCallback) -> str:
    """Apply a verified n8n callback to the stored analysis."""
    analysis = db.scalar(select(Analysis).where(Analysis.id == cb.analysis_id).with_for_update())
    if analysis is None:
        raise AppError(404, "ANALYSIS_NOT_FOUND", "Unknown analysis")
    run = db.get(WorkflowRun, cb.run_id)
    if run is None or run.analysis_id != analysis.id:
        raise AppError(409, "RUN_MISMATCH", "run_id does not belong to this analysis")
    latest = max(analysis.workflow_runs, key=lambda r: r.attempt)
    if run.id != latest.id:
        return "ignored_stale_run"
    if analysis.status in TERMINAL:
        return "ignored_already_terminal"

    run.last_callback_at = _now()
    if cb.execution_id and not run.n8n_execution_id:
        run.n8n_execution_id = cb.execution_id

    if cb.event in ("running", "progress"):
        run.status = WorkflowRunStatus.RUNNING
        analysis.status = AnalysisStatus.RUNNING
        analysis.started_at = analysis.started_at or _now()
        analysis.progress = (cb.progress or "Running")[:200]
        db.commit()
        return "updated"

    if cb.event == "failed":
        err = cb.error
        outcome = _fail_or_auto_retry(
            db, analysis, run, err.code if err else "WORKFLOW_ERROR", err.message if err else "Workflow failed"
        )
        db.commit()
        return outcome

    if not cb.report:
        _fail(analysis, run, "REPORT_MISSING", "Workflow completed without a report")
        db.commit()
        return "failed"
    try:
        content = ReportContent.model_validate(cb.report)
    except ValidationError as exc:
        log.warning("analysis %s: invalid report: %s", analysis.id, exc.errors()[:3])
        outcome = _fail_or_auto_retry(
            db, analysis, run, "REPORT_INVALID", f"LLM output failed schema validation: {exc.error_count()} error(s)"
        )
        db.commit()
        return outcome

    content, _ = enforce_grounding(content)
    llm = cb.llm or {}
    content.meta.llm_provider = llm.get("provider") or content.meta.llm_provider
    content.meta.llm_model = llm.get("model") or content.meta.llm_model
    content.meta.workflow_execution_id = run.n8n_execution_id
    content.meta.generated_at = content.meta.generated_at or _now().isoformat()

    report_json = content.model_dump(mode="json")
    md = render_markdown(analysis, content)
    html = render_html(analysis, content)
    report = analysis.report or Report(analysis_id=analysis.id, customer_id=analysis.customer_id)
    report.report_json = report_json
    report.report_markdown = md
    report.report_html = html
    report.llm_provider = content.meta.llm_provider
    report.llm_model = content.meta.llm_model
    db.add(report)

    analysis.status = AnalysisStatus.COMPLETED
    analysis.completed_at = _now()
    analysis.progress = "Report ready"
    run.status = WorkflowRunStatus.COMPLETED
    run.finished_at = _now()
    db.commit()
    return "completed"


def reconcile_if_stale(db: Session, analysis: Analysis) -> None:
    """Check n8n directly, or time out, when callbacks stop arriving."""
    if analysis.status in TERMINAL:
        return
    s = get_settings()
    now = _now()
    run = max(analysis.workflow_runs, key=lambda r: r.attempt) if analysis.workflow_runs else None
    last_activity = max(
        filter(None, [analysis.updated_at, run.last_callback_at if run else None, run.triggered_at if run else None])
    )
    started = run.triggered_at if run else analysis.created_at

    if now - started > timedelta(seconds=s.analysis_timeout_seconds):
        _fail(analysis, run, "WORKFLOW_TIMEOUT", f"No result from n8n within {s.analysis_timeout_seconds}s")
        db.commit()
        return

    if run and run.n8n_execution_id and now - last_activity > timedelta(seconds=s.analysis_stale_seconds):
        status = n8n_client.get_execution_status(run.n8n_execution_id)
        if status in ("error", "crashed", "canceled"):
            _fail(analysis, run, "WORKFLOW_EXECUTION_FAILED", f"n8n execution {run.n8n_execution_id} ended with status '{status}'")
            db.commit()
        elif status == "success":
            # Execution finished but its final callback never arrived.
            _fail(analysis, run, "CALLBACK_NOT_RECEIVED", "n8n finished but the result callback was not received")
            db.commit()


def email_delivery_status(deliveries: list[EmailDelivery]) -> str:
    if not deliveries:
        return "not_requested"
    return max(deliveries, key=lambda d: d.created_at).status.value


def to_out(analysis: Analysis) -> AnalysisOut:
    run = max(analysis.workflow_runs, key=lambda r: r.attempt) if analysis.workflow_runs else None
    s = get_settings()
    return AnalysisOut(
        id=analysis.id,
        status=analysis.status.value,
        progress=analysis.progress,
        error=ErrorInfo(code=analysis.error_code, message=analysis.error_message) if analysis.error_code else None,
        company={"name": analysis.company_name, "website": analysis.company_website, "description": analysis.company_description},
        competitors=analysis.competitors,
        priorities=analysis.priorities or [],
        recipient_email=analysis.recipient_email,
        report_available=analysis.report is not None,
        report_url=f"{s.app_base_url}/analyses/{analysis.id}/report" if analysis.report is not None else None,
        email_delivery_status=email_delivery_status(analysis.email_deliveries),
        latest_workflow_run=WorkflowRunOut.model_validate(run) if run else None,
        email_deliveries=[EmailDeliveryOut.model_validate(d) for d in analysis.email_deliveries],
        created_at=analysis.created_at,
        started_at=analysis.started_at,
        completed_at=analysis.completed_at,
    )


def to_summary(analysis: Analysis) -> AnalysisSummary:
    return AnalysisSummary(
        id=analysis.id,
        status=analysis.status.value,
        company_name=analysis.company_name,
        competitor_names=[c["name"] for c in analysis.competitors],
        email_delivery_status=email_delivery_status(analysis.email_deliveries),
        created_at=analysis.created_at,
    )
