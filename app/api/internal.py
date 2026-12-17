"""Callback endpoint used by n8n."""
import json
import logging

from fastapi import APIRouter, BackgroundTasks, Header, Request
from pydantic import ValidationError

from app.api.deps import DB
from app.core.errors import AppError
from app.core.security import verify_callback_signature
from app.schemas.callback import N8nCallback
from app.services.analyses import apply_callback, dispatch_run, latest_run_id

router = APIRouter(prefix="/internal/n8n", tags=["internal"])
log = logging.getLogger(__name__)


@router.post("/callback")
async def n8n_callback(
    request: Request,
    db: DB,
    background: BackgroundTasks,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
    x_timestamp: str | None = Header(default=None, alias="X-Timestamp"),
):
    """Status or result from n8n, signed with HMAC-SHA256 over "{timestamp}.{body}"."""
    raw = await request.body()
    if not verify_callback_signature(x_timestamp, x_signature, raw):
        raise AppError(401, "INVALID_SIGNATURE", "Callback signature invalid or expired")
    try:
        cb = N8nCallback.model_validate(json.loads(raw))
    except (ValueError, ValidationError) as exc:
        raise AppError(422, "INVALID_CALLBACK", f"Malformed callback: {exc.__class__.__name__}") from None
    outcome = apply_callback(db, cb)
    if outcome == "auto_retry":
        background.add_task(dispatch_run, latest_run_id(db, cb.analysis_id))
    log.info("callback analysis=%s run=%s event=%s -> %s", cb.analysis_id, cb.run_id, cb.event, outcome)
    return {"ok": True, "outcome": outcome}
