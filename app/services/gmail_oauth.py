"""Gmail OAuth 2.0 per customer (authorization code + PKCE).

/gmail/connect stores a single-use state (hashed, 10 min, bound to the customer)
and returns the Google consent URL. /gmail/callback finds the customer from that
state, exchanges the code and stores the refresh token encrypted. Tokens are
never returned by the API, logged or sent to n8n.
"""
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import decrypt_secret, encrypt_secret, pkce_challenge, random_token, sha256_hex
from app.models import Customer, GmailConnection, GmailConnectionStatus, OAuthState

log = logging.getLogger(__name__)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
SCOPES = ["openid", "email", GMAIL_SEND_SCOPE]


class GmailAuthError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _now() -> datetime:
    return datetime.now(UTC)


def _require_config() -> None:
    if not get_settings().gmail_configured:
        raise AppError(
            503,
            "GMAIL_OAUTH_NOT_CONFIGURED",
            "Gmail OAuth is not configured on the server (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET)",
        )


def start_connect(db: Session, customer: Customer, login_hint: str | None = None) -> tuple[str, int]:
    _require_config()
    s = get_settings()
    state = random_token(32)
    verifier = random_token(48)
    db.add(
        OAuthState(
            customer_id=customer.id,
            state_hash=sha256_hex(state),
            code_verifier_enc=encrypt_secret(verifier),
            expires_at=_now() + timedelta(seconds=s.oauth_state_ttl_seconds),
        )
    )
    db.commit()
    params = {
        "client_id": s.google_client_id,
        "redirect_uri": s.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent select_account",  # ensures a refresh token is returned
        "include_granted_scopes": "false",
        "state": state,
        "code_challenge": pkce_challenge(verifier),
        "code_challenge_method": "S256",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}", s.oauth_state_ttl_seconds


def complete_connect(db: Session, code: str | None, state: str | None, error: str | None) -> GmailConnection:
    _require_config()
    if not state:
        raise AppError(400, "OAUTH_STATE_MISSING", "Missing OAuth state")
    row = db.scalar(select(OAuthState).where(OAuthState.state_hash == sha256_hex(state)).with_for_update())
    if row is None:
        raise AppError(400, "OAUTH_STATE_INVALID", "Unknown OAuth state")
    if row.used_at is not None:
        raise AppError(400, "OAUTH_STATE_REUSED", "This OAuth link was already used - start again from /gmail/connect")
    if row.expires_at < _now():
        raise AppError(400, "OAUTH_STATE_EXPIRED", "OAuth state expired - start again from /gmail/connect")
    row.used_at = _now()
    db.commit()  # state is single-use

    if error:
        raise AppError(400, "OAUTH_DENIED", f"Google returned an error: {error}")
    if not code:
        raise AppError(400, "OAUTH_CODE_MISSING", "Missing authorization code")

    s = get_settings()
    try:
        token_resp = httpx.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": s.google_client_id,
                "client_secret": s.google_client_secret,
                "redirect_uri": s.google_redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": decrypt_secret(row.code_verifier_enc),
            },
            timeout=15,
        )
    except httpx.HTTPError as exc:
        raise AppError(502, "GOOGLE_UNREACHABLE", f"Could not reach Google: {exc.__class__.__name__}") from None
    if token_resp.status_code != 200:
        err = _json(token_resp).get("error", "unknown_error")
        raise AppError(400, "OAUTH_EXCHANGE_FAILED", f"Token exchange failed: {err}")
    tokens = _json(token_resp)

    granted = set((tokens.get("scope") or "").split())
    if GMAIL_SEND_SCOPE not in granted:
        raise AppError(
            400,
            "GMAIL_SCOPE_NOT_GRANTED",
            "The gmail.send permission was not granted - tick the 'Send email on your behalf' box on the consent screen",
        )
    access_token = tokens["access_token"]
    info = _userinfo(access_token)
    email = (info.get("email") or "").lower()
    sub = info.get("sub")
    if not email or not sub or info.get("email_verified") is False:
        raise AppError(400, "GOOGLE_ACCOUNT_UNVERIFIED", "Could not determine a verified Google account email")

    # A Gmail account can be connected to only one customer.
    other = db.scalar(
        select(GmailConnection).where(
            GmailConnection.google_sub == sub,
            GmailConnection.customer_id != row.customer_id,
            GmailConnection.status != GmailConnectionStatus.DISCONNECTED,
        )
    )
    if other is not None:
        raise AppError(409, "GMAIL_ACCOUNT_IN_USE", "This Gmail account is already connected to a different customer")

    conn = db.scalar(select(GmailConnection).where(GmailConnection.customer_id == row.customer_id).with_for_update())
    if conn is None:
        conn = GmailConnection(customer_id=row.customer_id, google_email=email, google_sub=sub)
        db.add(conn)
    refresh = tokens.get("refresh_token")
    if not refresh and (conn.refresh_token_enc is None or conn.google_sub != sub):
        raise AppError(400, "NO_REFRESH_TOKEN", "Google did not return a refresh token; remove the app's access and reconnect")
    conn.google_email = email
    conn.google_sub = sub
    if refresh:
        conn.refresh_token_enc = encrypt_secret(refresh)
    conn.access_token_enc = encrypt_secret(access_token)
    conn.access_token_expires_at = _now() + timedelta(seconds=int(tokens.get("expires_in", 3600)))
    conn.scopes = " ".join(sorted(granted))
    conn.status = GmailConnectionStatus.ACTIVE
    conn.last_error = None
    conn.connected_at = _now()
    db.commit()
    log.info("customer %s connected gmail sender %s", row.customer_id, email)
    return conn


@dataclass
class SenderCredentials:
    connection_id: object
    email: str
    access_token: str


def get_sender_credentials(db: Session, customer_id) -> SenderCredentials:
    """Return a valid access token for the customer, refreshing it if needed."""
    conn = db.scalar(select(GmailConnection).where(GmailConnection.customer_id == customer_id).with_for_update())
    if conn is None or conn.status == GmailConnectionStatus.DISCONNECTED:
        raise GmailAuthError("GMAIL_NOT_CONNECTED", "No Gmail account is connected for this customer")
    if conn.status == GmailConnectionStatus.NEEDS_REAUTH:
        raise GmailAuthError("GMAIL_REAUTH_REQUIRED", conn.last_error or "Gmail authorisation must be renewed")

    if conn.access_token_enc and conn.access_token_expires_at and conn.access_token_expires_at > _now() + timedelta(seconds=60):
        return SenderCredentials(conn.id, conn.google_email, decrypt_secret(conn.access_token_enc))

    s = get_settings()
    if not conn.refresh_token_enc:
        _mark_reauth(db, conn, "No refresh token stored")
        raise GmailAuthError("GMAIL_REAUTH_REQUIRED", "No refresh token stored; reconnect Gmail")
    try:
        resp = httpx.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": s.google_client_id,
                "client_secret": s.google_client_secret,
                "refresh_token": decrypt_secret(conn.refresh_token_enc),
                "grant_type": "refresh_token",
            },
            timeout=15,
        )
    except httpx.HTTPError as exc:
        db.rollback()
        raise GmailAuthError("GOOGLE_UNREACHABLE", f"Could not refresh Gmail token: {exc.__class__.__name__}") from None
    body = _json(resp)
    if resp.status_code != 200:
        err = body.get("error", f"http_{resp.status_code}")
        if err in ("invalid_grant", "unauthorized_client", "invalid_client"):
            # Revoked, password changed, or expired (7 days in Testing mode).
            _mark_reauth(db, conn, f"Google rejected the refresh token ({err}); reconnect Gmail")
            raise GmailAuthError("GMAIL_REAUTH_REQUIRED", f"Google rejected the stored authorisation ({err}); reconnect Gmail")
        db.rollback()
        raise GmailAuthError("GMAIL_TOKEN_REFRESH_FAILED", f"Token refresh failed ({err})")

    conn.access_token_enc = encrypt_secret(body["access_token"])
    conn.access_token_expires_at = _now() + timedelta(seconds=int(body.get("expires_in", 3600)))
    if body.get("refresh_token"):  # Google may rotate it
        conn.refresh_token_enc = encrypt_secret(body["refresh_token"])
    db.commit()
    return SenderCredentials(conn.id, conn.google_email, body["access_token"])


def mark_needs_reauth(db: Session, customer_id, reason: str) -> None:
    conn = db.scalar(select(GmailConnection).where(GmailConnection.customer_id == customer_id))
    if conn is not None:
        _mark_reauth(db, conn, reason)


def _mark_reauth(db: Session, conn: GmailConnection, reason: str) -> None:
    conn.status = GmailConnectionStatus.NEEDS_REAUTH
    conn.last_error = reason
    conn.access_token_enc = None
    conn.access_token_expires_at = None
    db.commit()


def disconnect(db: Session, customer: Customer) -> bool:
    conn = db.scalar(select(GmailConnection).where(GmailConnection.customer_id == customer.id).with_for_update())
    if conn is None or conn.status == GmailConnectionStatus.DISCONNECTED:
        return False
    token_enc = conn.refresh_token_enc or conn.access_token_enc
    if token_enc:
        try:  # best-effort revoke
            httpx.post(GOOGLE_REVOKE_URL, data={"token": decrypt_secret(token_enc)}, timeout=10)
        except (httpx.HTTPError, ValueError):
            log.warning("customer %s: token revoke at Google failed (continuing)", customer.id)
    conn.status = GmailConnectionStatus.DISCONNECTED
    conn.refresh_token_enc = None
    conn.access_token_enc = None
    conn.access_token_expires_at = None
    conn.last_error = None
    db.commit()
    return True


def get_connection(db: Session, customer_id) -> GmailConnection | None:
    return db.scalar(select(GmailConnection).where(GmailConnection.customer_id == customer_id))


def _userinfo(access_token: str) -> dict:
    try:
        resp = httpx.get(GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"}, timeout=15)
    except httpx.HTTPError:
        raise AppError(502, "GOOGLE_UNREACHABLE", "Could not read Google account info") from None
    if resp.status_code != 200:
        raise AppError(400, "GOOGLE_USERINFO_FAILED", "Could not read Google account info")
    return _json(resp)


def _json(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}
