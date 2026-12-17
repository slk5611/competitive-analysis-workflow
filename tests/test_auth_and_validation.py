from tests.conftest import analysis_body, register_and_login


def test_register_login_me(client):
    headers = register_and_login(client, "alice@example.com", "Alice")
    me = client.get("/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "alice@example.com"
    assert "password" not in me.text and "password_hash" not in me.text


def test_duplicate_email_rejected(client):
    register_and_login(client, "dup@example.com")
    r = client.post("/auth/register", json={"email": "DUP@example.com", "password": "another-pass-1", "name": "X"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"


def test_wrong_password(client):
    register_and_login(client, "bob@example.com")
    r = client.post("/auth/login", json={"email": "bob@example.com", "password": "wrong-password"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "INVALID_CREDENTIALS"


def test_endpoints_require_token(client):
    for method, path in [("get", "/auth/me"), ("get", "/analyses"), ("post", "/analyses"), ("get", "/gmail/status"), ("get", "/gmail/connect")]:
        r = getattr(client, method)(path)
        assert r.status_code == 401, path


def test_invalid_token_rejected(client):
    r = client.get("/analyses", headers={"Authorization": "Bearer not-a-jwt"})
    assert r.status_code == 401


def test_caller_supplied_customer_id_is_rejected(client, customer_a):
    body = analysis_body(customer_id="00000000-0000-0000-0000-000000000000")
    r = client.post("/analyses", json=body, headers=customer_a)
    assert r.status_code == 422
    assert any(d["loc"][-1] == "customer_id" for d in r.json()["error"]["details"])


def test_exactly_two_competitors_required(client, customer_a):
    body = analysis_body()
    body["competitors"] = body["competitors"][:1]
    assert client.post("/analyses", json=body, headers=customer_a).status_code == 422
    body["competitors"] = analysis_body()["competitors"] * 2
    assert client.post("/analyses", json=body, headers=customer_a).status_code == 422


def test_company_needs_website_or_description(client, customer_a):
    body = analysis_body()
    body["company"] = {"name": "Acme"}
    r = client.post("/analyses", json=body, headers=customer_a)
    assert r.status_code == 422


def test_invalid_recipient_and_urls(client, customer_a):
    assert client.post("/analyses", json=analysis_body(recipient="not-an-email"), headers=customer_a).status_code == 422
    body = analysis_body()
    body["competitors"][0]["website"] = "ftp://rival.example.com"
    assert client.post("/analyses", json=body, headers=customer_a).status_code == 422


def test_unknown_priority_rejected(client, customer_a):
    assert client.post("/analyses", json=analysis_body(priorities=["astrology"]), headers=customer_a).status_code == 422


def test_company_and_competitors_must_differ(client, customer_a):
    body = analysis_body()
    body["competitors"][0]["name"] = "Acme Analytics"
    assert client.post("/analyses", json=body, headers=customer_a).status_code == 422


def test_internal_research_targets_rejected(client, customer_a):
    for url in ["http://localhost:8000", "http://127.0.0.1/", "http://192.168.1.1", "http://169.254.169.254/latest", "http://postgres:5432", "http://api.internal/"]:
        body = analysis_body()
        body["competitors"][0]["website"] = url
        assert client.post("/analyses", json=body, headers=customer_a).status_code == 422, url


def test_access_log_redacts_oauth_code_and_state():
    import logging

    from app.core.logging import AccessLogQueryFilter

    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 0, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "GET", "/gmail/callback?state=abc123&iss=x&code=4/0SECRET&scope=email", "1.1", 200), None,
    )
    AccessLogQueryFilter().filter(record)
    line = record.getMessage()
    assert "4/0SECRET" not in line and "abc123" not in line
    assert "code=[REDACTED]" in line and "state=[REDACTED]" in line and "iss=x" in line
