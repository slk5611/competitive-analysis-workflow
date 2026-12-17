"""Client for the n8n workflow webhook and execution API."""
import json
import logging
import time
from dataclasses import dataclass

import httpx

from app.core.config import get_settings
from app.core.security import hmac_sign

log = logging.getLogger(__name__)


class N8nTriggerError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class TriggerResult:
    execution_id: str | None


def trigger_workflow(payload: dict, attempts: int = 3) -> TriggerResult:
    """POST the job to the n8n webhook. Retries network errors and 5xx, not 4xx."""
    s = get_settings()
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    last_error = "unknown error"
    for attempt in range(1, attempts + 1):
        # Signed per attempt with HMAC over "{ts}.{body}"; the secret itself is never sent.
        ts = str(int(time.time()))
        headers = {
            "Content-Type": "application/json",
            "X-Timestamp": ts,
            "X-Signature": hmac_sign(ts, body, s.n8n_webhook_secret),
        }
        try:
            resp = httpx.post(s.n8n_webhook_url, content=body, headers=headers, timeout=s.n8n_trigger_timeout_seconds)
        except httpx.HTTPError as exc:
            last_error = f"n8n unreachable: {exc.__class__.__name__}"
            log.warning("n8n trigger attempt %s failed: %s", attempt, last_error)
        else:
            if resp.status_code in (200, 202):
                body = _json(resp)
                return TriggerResult(execution_id=str(body.get("execution_id")) if body.get("execution_id") else None)
            if resp.status_code == 404:
                raise N8nTriggerError(
                    "N8N_WORKFLOW_NOT_ACTIVE", "n8n webhook not found - is the workflow imported and active?"
                )
            if 400 <= resp.status_code < 500:
                body = _json(resp)
                raise N8nTriggerError(
                    "N8N_REJECTED_REQUEST",
                    f"n8n rejected the request ({resp.status_code}): {body.get('message') or resp.text[:200]}",
                )
            last_error = f"n8n returned HTTP {resp.status_code}"
            log.warning("n8n trigger attempt %s failed: %s", attempt, last_error)
        if attempt < attempts:
            time.sleep(0.5 * 2 ** (attempt - 1))
    raise N8nTriggerError("N8N_UNAVAILABLE", last_error)


def get_execution_status(execution_id: str) -> str | None:
    """Return the n8n execution status, or None if it can't be checked."""
    s = get_settings()
    if not s.n8n_api_key or not execution_id:
        return None
    try:
        resp = httpx.get(
            f"{s.n8n_api_url}/executions/{execution_id}",
            headers={"X-N8N-API-KEY": s.n8n_api_key},
            timeout=10,
        )
    except httpx.HTTPError:
        return None
    if resp.status_code != 200:
        return None
    body = _json(resp)
    if body.get("status"):
        return str(body["status"])
    if body.get("finished") is True:
        return "success"
    return None


def _json(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}
