"""Gmail OAuth connection + customer-specific sender selection + delivery status.

Google's OAuth/token/userinfo endpoints and the Gmail send API are MOCKED with
respx in these tests. Assertions check WHICH customer's token is used for
each send and what is recorded - the live flow is covered by scripts/demo.sh.
"""
import base64
import email
import json
from urllib.parse import parse_qs, urlparse

import httpx
import respx

from app.services.gmail_oauth import GMAIL_SEND_SCOPE, GOOGLE_TOKEN_URL, GOOGLE_USERINFO_URL
from app.services.gmail_sender import GMAIL_SEND_URL
from tests.conftest import analysis_body, complete_analysis

SCOPES = f"openid https://www.googleapis.com/auth/userinfo.email {GMAIL_SEND_SCOPE}"


def connect_gmail(client, headers, google_email, sub, access_token, refresh_token="refresh-" + "x"):
    """Run the real /gmail/connect -> /gmail/callback flow against mocked Google."""
    r = client.get("/gmail/connect", headers=headers)
    assert r.status_code == 200
    url = urlparse(r.json()["authorization_url"])
    q = parse_qs(url.query)
    assert url.netloc == "accounts.google.com"
    assert q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"]
    assert GMAIL_SEND_SCOPE in q["scope"][0]
    state = q["state"][0]
    with respx.mock(assert_all_called=True) as m:
        m.post(GOOGLE_TOKEN_URL).respond(
            200, json={"access_token": access_token, "refresh_token": refresh_token, "expires_in": 3599, "scope": SCOPES, "token_type": "Bearer"}
        )
        m.get(GOOGLE_USERINFO_URL).respond(200, json={"sub": sub, "email": google_email, "email_verified": True})
        cb = client.get("/gmail/callback", params={"code": "auth-code", "state": state})
    assert cb.status_code == 200, cb.text
    assert google_email in cb.text
    return state


def decode_sent(request: httpx.Request) -> email.message.Message:
    raw = json.loads(request.content)["raw"]
    return email.message_from_bytes(base64.urlsafe_b64decode(raw))


def test_status_never_exposes_tokens(client, customer_a):
    connect_gmail(client, customer_a, "sender-a@gmail.com", "sub-a", "ya29.access-token-A", "1//refresh-token-A")
    r = client.get("/gmail/status", headers=customer_a)
    body = r.json()
    assert body["connected"] is True and body["sender_email"] == "sender-a@gmail.com"
    assert "ya29" not in r.text and "refresh-token" not in r.text


def test_tokens_encrypted_at_rest(client, customer_a):
    from app.core.database import SessionLocal
    from app.models import GmailConnection

    connect_gmail(client, customer_a, "sender-a@gmail.com", "sub-a", "ya29.access-token-A", "1//refresh-token-A")
    db = SessionLocal()
    conn = db.query(GmailConnection).one()
    assert "refresh-token-A" not in conn.refresh_token_enc and "access-token-A" not in conn.access_token_enc
    db.close()


def test_oauth_state_single_use_and_bound(client, customer_a):
    state = connect_gmail(client, customer_a, "sender-a@gmail.com", "sub-a", "ya29.A")
    reuse = client.get("/gmail/callback", params={"code": "auth-code", "state": state})
    assert reuse.status_code == 400 and "OAUTH_STATE_REUSED" in reuse.text
    forged = client.get("/gmail/callback", params={"code": "auth-code", "state": "made-up"})
    assert forged.status_code == 400 and "OAUTH_STATE_INVALID" in forged.text


def test_scope_not_granted(client, customer_a):
    r = client.get("/gmail/connect", headers=customer_a)
    state = parse_qs(urlparse(r.json()["authorization_url"]).query)["state"][0]
    with respx.mock() as m:
        m.post(GOOGLE_TOKEN_URL).respond(200, json={"access_token": "a", "refresh_token": "r", "expires_in": 3599, "scope": "openid email"})
        cb = client.get("/gmail/callback", params={"code": "c", "state": state})
    assert cb.status_code == 400 and "GMAIL_SCOPE_NOT_GRANTED" in cb.text
    assert client.get("/gmail/status", headers=customer_a).json()["connected"] is False


def test_same_gmail_account_cannot_be_claimed_by_two_customers(client, customer_a, customer_b):
    connect_gmail(client, customer_a, "shared@gmail.com", "sub-shared", "ya29.A")
    r = client.get("/gmail/connect", headers=customer_b)
    state = parse_qs(urlparse(r.json()["authorization_url"]).query)["state"][0]
    with respx.mock() as m:
        m.post(GOOGLE_TOKEN_URL).respond(200, json={"access_token": "b", "refresh_token": "rb", "expires_in": 3599, "scope": SCOPES})
        m.get(GOOGLE_USERINFO_URL).respond(200, json={"sub": "sub-shared", "email": "shared@gmail.com", "email_verified": True})
        cb = client.get("/gmail/callback", params={"code": "c", "state": state})
    assert cb.status_code == 409 and "GMAIL_ACCOUNT_IN_USE" in cb.text


def test_each_customer_sends_from_own_account_to_own_recipient(client, customer_a, customer_b):
    connect_gmail(client, customer_a, "sender-a@gmail.com", "sub-a", "ya29.TOKEN-A")
    connect_gmail(client, customer_b, "sender-b@gmail.com", "sub-b", "ya29.TOKEN-B")
    a = client.post("/analyses", json=analysis_body("Acme Analytics", "manager-a@example.com"), headers=customer_a).json()["id"]
    b = client.post("/analyses", json=analysis_body("Beta Bikes", "manager-b@example.com"), headers=customer_b).json()["id"]
    complete_analysis(client, customer_a, a)
    complete_analysis(client, customer_b, b)

    with respx.mock() as m:
        route = m.post(GMAIL_SEND_URL)
        route.side_effect = lambda req: httpx.Response(200, json={"id": f"msg-{req.headers['authorization'][-1]}", "threadId": "t"})
        ra = client.post(f"/analyses/{a}/send-email", headers=customer_a)
        rb = client.post(f"/analyses/{b}/send-email", headers=customer_b)

    assert ra.status_code == 201 and rb.status_code == 201
    sent_a, sent_b = route.calls[0].request, route.calls[1].request
    # Customer A's send used A's token, From A, To A's recipient
    assert sent_a.headers["authorization"] == "Bearer ya29.TOKEN-A"
    msg_a = decode_sent(sent_a)
    assert "sender-a@gmail.com" in msg_a["From"] and msg_a["To"] == "manager-a@example.com"
    assert "Acme Analytics" in msg_a["Subject"]
    # Customer B's send used B's token, From B, To B's recipient
    assert sent_b.headers["authorization"] == "Bearer ya29.TOKEN-B"
    msg_b = decode_sent(sent_b)
    assert "sender-b@gmail.com" in msg_b["From"] and msg_b["To"] == "manager-b@example.com"
    assert "Beta Bikes" in msg_b["Subject"]
    # report attached as JSON + Markdown
    names = [p.get_filename() for p in msg_a.walk() if p.get_filename()]
    assert any(n.endswith(".json") for n in names) and any(n.endswith(".md") for n in names)

    da, db_ = ra.json(), rb.json()
    assert da["status"] == "sent" and da["sender_email"] == "sender-a@gmail.com" and da["provider_message_id"] == "msg-A"
    assert db_["status"] == "sent" and db_["sender_email"] == "sender-b@gmail.com" and db_["recipient_email"] == "manager-b@example.com"
    detail = client.get(f"/analyses/{a}", headers=customer_a).json()
    assert detail["status"] == "completed" and detail["email_delivery_status"] == "sent"


def test_no_gmail_connection_fails_delivery_not_analysis(client, customer_a):
    a = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    complete_analysis(client, customer_a, a)
    r = client.post(f"/analyses/{a}/send-email", headers=customer_a)
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "GMAIL_NOT_CONNECTED"
    assert err["details"]["analysis_status"] == "completed"
    assert err["details"]["email_delivery"]["status"] == "failed"
    detail = client.get(f"/analyses/{a}", headers=customer_a).json()
    assert detail["status"] == "completed" and detail["email_delivery_status"] == "failed"


def test_gmail_rejection_is_not_reported_as_sent(client, customer_a):
    connect_gmail(client, customer_a, "sender-a@gmail.com", "sub-a", "ya29.A")
    a = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    complete_analysis(client, customer_a, a)
    with respx.mock() as m:
        m.post(GMAIL_SEND_URL).respond(400, json={"error": {"code": 400, "message": "Invalid To header"}})
        r = client.post(f"/analyses/{a}/send-email", headers=customer_a)
    assert r.status_code == 502
    delivery = r.json()["error"]["details"]["email_delivery"]
    assert delivery["status"] == "failed" and delivery["error_code"] == "GMAIL_SEND_REJECTED"
    assert delivery["provider_message_id"] is None and delivery["sent_at"] is None
    assert client.get(f"/analyses/{a}", headers=customer_a).json()["status"] == "completed"


def test_revoked_refresh_token_marks_reauth(client, customer_a):
    from datetime import UTC, datetime, timedelta

    from app.core.database import SessionLocal
    from app.models import GmailConnection

    connect_gmail(client, customer_a, "sender-a@gmail.com", "sub-a", "ya29.A")
    db = SessionLocal()
    conn = db.query(GmailConnection).one()
    conn.access_token_expires_at = datetime.now(UTC) - timedelta(minutes=1)  # force refresh
    db.commit()
    db.close()
    a = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    complete_analysis(client, customer_a, a)
    with respx.mock(assert_all_called=False) as m:
        m.post(GOOGLE_TOKEN_URL).respond(400, json={"error": "invalid_grant", "error_description": "Token has been expired or revoked."})
        send = m.post(GMAIL_SEND_URL)  # must not be called
        r = client.post(f"/analyses/{a}/send-email", headers=customer_a)
    assert r.status_code == 409 and r.json()["error"]["code"] == "GMAIL_REAUTH_REQUIRED"
    assert not send.called
    st = client.get("/gmail/status", headers=customer_a).json()
    assert st["status"] == "needs_reauth" and st["connected"] is False


def test_expired_access_token_is_refreshed(client, customer_a):
    from datetime import UTC, datetime, timedelta

    from app.core.database import SessionLocal
    from app.models import GmailConnection

    connect_gmail(client, customer_a, "sender-a@gmail.com", "sub-a", "ya29.OLD")
    db = SessionLocal()
    conn = db.query(GmailConnection).one()
    conn.access_token_expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    db.close()
    a = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    complete_analysis(client, customer_a, a)
    with respx.mock() as m:
        m.post(GOOGLE_TOKEN_URL).respond(200, json={"access_token": "ya29.NEW", "expires_in": 3599})
        send = m.post(GMAIL_SEND_URL).respond(200, json={"id": "m1"})
        r = client.post(f"/analyses/{a}/send-email", headers=customer_a)
    assert r.status_code == 201
    assert send.calls[0].request.headers["authorization"] == "Bearer ya29.NEW"


def test_recipient_must_differ_from_sender(client, customer_a):
    connect_gmail(client, customer_a, "sender-a@gmail.com", "sub-a", "ya29.A")
    a = client.post("/analyses", json=analysis_body(recipient="sender-a@gmail.com"), headers=customer_a).json()["id"]
    complete_analysis(client, customer_a, a)
    with respx.mock(assert_all_called=False) as m:
        send = m.post(GMAIL_SEND_URL)  # must not be called
        r = client.post(f"/analyses/{a}/send-email", headers=customer_a)
    assert r.status_code == 422 and r.json()["error"]["code"] == "RECIPIENT_SAME_AS_SENDER"
    assert not send.called


def test_cannot_email_before_report_ready(client, customer_a):
    connect_gmail(client, customer_a, "sender-a@gmail.com", "sub-a", "ya29.A")
    a = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    r = client.post(f"/analyses/{a}/send-email", headers=customer_a)
    assert r.status_code == 409 and r.json()["error"]["code"] == "REPORT_NOT_READY"


def test_disconnect_revokes_and_removes_tokens(client, customer_a):
    from app.core.database import SessionLocal
    from app.models import GmailConnection

    connect_gmail(client, customer_a, "sender-a@gmail.com", "sub-a", "ya29.A")
    with respx.mock() as m:
        revoke = m.post("https://oauth2.googleapis.com/revoke").respond(200)
        r = client.delete("/gmail/connection", headers=customer_a)
    assert r.json() == {"disconnected": True} and revoke.called
    db = SessionLocal()
    conn = db.query(GmailConnection).one()
    assert conn.refresh_token_enc is None and conn.access_token_enc is None
    db.close()
    assert client.get("/gmail/status", headers=customer_a).json()["connected"] is False
