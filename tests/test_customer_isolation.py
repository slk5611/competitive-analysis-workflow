"""Customer A must never see or act on Customer B's analyses, reports or email connection."""
from tests.conftest import analysis_body, complete_analysis


def _two_customers_with_reports(client, customer_a, customer_b):
    a = client.post("/analyses", json=analysis_body("Acme Analytics", "manager-a@example.com"), headers=customer_a).json()["id"]
    b = client.post("/analyses", json=analysis_body("Beta Bikes", "manager-b@example.com"), headers=customer_b).json()["id"]
    complete_analysis(client, customer_a, a)
    complete_analysis(client, customer_b, b)
    return a, b


def test_list_only_shows_own_analyses(client, customer_a, customer_b):
    a, b = _two_customers_with_reports(client, customer_a, customer_b)
    ids_a = {x["id"] for x in client.get("/analyses", headers=customer_a).json()}
    ids_b = {x["id"] for x in client.get("/analyses", headers=customer_b).json()}
    assert ids_a == {a} and ids_b == {b}


def test_cannot_read_other_customers_analysis_or_report(client, customer_a, customer_b):
    a, b = _two_customers_with_reports(client, customer_a, customer_b)
    for path in [f"/analyses/{b}", f"/analyses/{b}/report", f"/analyses/{b}/report?format=html", f"/analyses/{b}/email-deliveries"]:
        r = client.get(path, headers=customer_a)
        assert r.status_code == 404, path  # 404, not 403: existence is not revealed
        assert "Beta Bikes" not in r.text
    assert client.get(f"/analyses/{a}/report", headers=customer_a).status_code == 200


def test_cannot_send_or_retry_other_customers_analysis(client, customer_a, customer_b):
    _, b = _two_customers_with_reports(client, customer_a, customer_b)
    r = client.post(f"/analyses/{b}/send-email", headers=customer_a, json={})
    assert r.status_code == 404
    assert client.post(f"/analyses/{b}/retry", headers=customer_a).status_code == 404


def test_send_email_has_no_sender_parameter(client, customer_a):
    """The sender cannot be chosen by the caller - extra fields are rejected."""
    a = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    complete_analysis(client, customer_a, a)
    for field in ["sender_email", "gmail_connection_id", "customer_id"]:
        r = client.post(f"/analyses/{a}/send-email", headers=customer_a, json={field: "x"})
        assert r.status_code == 422, field


def test_reports_are_bound_to_owner_in_db(client, customer_a, customer_b):
    from app.core.database import SessionLocal
    from app.models import Analysis, Report

    a, b = _two_customers_with_reports(client, customer_a, customer_b)
    db = SessionLocal()
    for aid in (a, b):
        analysis = db.get(Analysis, aid)
        report = db.query(Report).filter_by(analysis_id=analysis.id).one()
        assert report.customer_id == analysis.customer_id
    db.close()
