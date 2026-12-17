from html import escape

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse

from app.api.deps import DB, CurrentCustomer
from app.core.errors import AppError
from app.services import gmail_oauth

router = APIRouter(prefix="/gmail", tags=["gmail"])


@router.get("/connect")
def connect(customer: CurrentCustomer, db: DB, login_hint: str | None = Query(default=None, max_length=320)):
    """Return the Google consent URL for connecting this customer's Gmail."""
    url, ttl = gmail_oauth.start_connect(db, customer, login_hint)
    return {"authorization_url": url, "expires_in": ttl, "customer_id": str(customer.id)}


@router.get("/callback", response_class=HTMLResponse, include_in_schema=True)
def callback(
    db: DB,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    """Google redirects here; the customer is found from the stored OAuth state."""
    try:
        conn = gmail_oauth.complete_connect(db, code, state, error)
    except AppError as exc:
        return HTMLResponse(_page("Gmail connection failed", f"{exc.code}: {exc.message}", ok=False), status_code=exc.status_code)
    return HTMLResponse(
        _page(
            "Gmail connected",
            f"Reports for customer '{conn.customer.name}' will now be sent from {conn.google_email}. You can close this tab.",
            ok=True,
        )
    )


@router.get("/status")
def connection_status(customer: CurrentCustomer, db: DB):
    """Connection details (no tokens)."""
    conn = gmail_oauth.get_connection(db, customer.id)
    if conn is None or conn.status.value == "disconnected":
        return {"connected": False, "status": "not_connected", "sender_email": None}
    return {
        "connected": conn.status.value == "active",
        "status": conn.status.value,
        "sender_email": conn.google_email,
        "scopes": conn.scopes.split(),
        "connected_at": conn.connected_at,
        "last_error": conn.last_error,
    }


@router.delete("/connection")
def disconnect(customer: CurrentCustomer, db: DB):
    """Revoke the token at Google and remove it from the database."""
    removed = gmail_oauth.disconnect(db, customer)
    return {"disconnected": removed}


def _page(title: str, message: str, ok: bool) -> str:
    color = "#047857" if ok else "#b91c1c"
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>{t}</title></head>"
        "<body style='font-family:sans-serif;max-width:560px;margin:60px auto'>"
        "<h2 style='color:{c}'>{t}</h2><p>{m}</p></body></html>"
    ).format(t=escape(title), c=color, m=escape(message))
