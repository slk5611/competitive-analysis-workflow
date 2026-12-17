"""Backend <-> n8n contract: triggering, signed callbacks, status tracking, failures.
The n8n webhook call itself is MOCKED here (see conftest.fake_n8n)."""
import time

from app.services import analyses as analyses_service
from app.services import n8n_client
from tests.conftest import analysis_body, complete_analysis, new_uuid, run_id_of, sample_report, signed_callback


def test_create_triggers_shared_workflow_without_customer_data(client, customer_a, fake_n8n):
    r = client.post("/analyses", json=analysis_body(), headers=customer_a)
    assert r.status_code == 202
    data = r.json()
    assert data["status"] == "queued"
    # background dispatch has run -> running with execution id
    detail = client.get(f"/analyses/{data['id']}", headers=customer_a).json()
    assert detail["status"] == "running"
    assert detail["latest_workflow_run"]["n8n_execution_id"] == "1001"
    assert len(fake_n8n) == 1
    payload = fake_n8n[0]
    assert payload["analysis_id"] == data["id"]
    assert payload["company"]["name"] == "Acme Analytics"
    # the workflow input carries no customer identity, recipient or credentials
    flat = str(payload).lower()
    assert "customer" not in flat and "manager-a@example.com" not in flat and "token" not in flat


def test_completed_callback_stores_report_for_owner(client, customer_a):
    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    complete_analysis(client, customer_a, aid)
    detail = client.get(f"/analyses/{aid}", headers=customer_a).json()
    assert detail["status"] == "completed"
    assert detail["report_available"] is True
    assert detail["email_delivery_status"] == "not_requested"

    rep = client.get(f"/analyses/{aid}/report", headers=customer_a).json()
    report = rep["report"]
    # grounding: citation to unknown S42 removed and fact downgraded; uncited "verified" cell downgraded
    acme_facts = report["company_profile"]["key_facts"]
    assert acme_facts[1]["source_ids"] == [] and acme_facts[1]["verification"] == "unverified"
    assert report["comparison_table"][0]["competitor_2"]["status"] == "unverified"
    assert [r["priority"] for r in report["recommendations"]] == [1, 2]
    md = rep["markdown"]
    for section in ["Executive summary", "Comparison table", "Strengths and weaknesses", "Opportunities", "Threats", "Prioritised recommendations", "Sources"]:
        assert section in md
    assert "https://rival-one.example.com/pricing" in md
    html = client.get(f"/analyses/{aid}/report?format=html", headers=customer_a)
    assert html.status_code == 200 and "<table" in html.text


def test_running_and_progress_callbacks(client, customer_a):
    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    run_id = run_id_of(client, customer_a, aid)
    r = signed_callback(client, {"analysis_id": aid, "run_id": run_id, "event": "progress", "progress": "Analysing 12 pages"})
    assert r.json()["outcome"] == "updated"
    detail = client.get(f"/analyses/{aid}", headers=customer_a).json()
    assert detail["status"] == "running" and detail["progress"] == "Analysing 12 pages"


def test_failed_callback_reports_error(client, customer_a):
    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    run_id = run_id_of(client, customer_a, aid)
    r = signed_callback(
        client,
        {"analysis_id": aid, "run_id": run_id, "event": "failed", "error": {"code": "LLM_API_ERROR", "message": "429 quota exceeded", "node": "LLM: Gemini"}},
    )
    assert r.status_code == 200
    detail = client.get(f"/analyses/{aid}", headers=customer_a).json()
    assert detail["status"] == "failed"
    assert detail["error"] == {"code": "LLM_API_ERROR", "message": "429 quota exceeded"}
    assert detail["latest_workflow_run"]["status"] == "failed"
    rep = client.get(f"/analyses/{aid}/report", headers=customer_a)
    assert rep.status_code == 404 and rep.json()["error"]["code"] == "REPORT_NOT_AVAILABLE"


def test_report_not_ready_while_running(client, customer_a):
    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    r = client.get(f"/analyses/{aid}/report", headers=customer_a)
    assert r.status_code == 409 and r.json()["error"]["code"] == "REPORT_NOT_READY"


def test_n8n_unavailable_marks_failed(client, customer_a, monkeypatch):
    def boom(payload, attempts=3):
        raise n8n_client.N8nTriggerError("N8N_UNAVAILABLE", "n8n unreachable: ConnectError")

    monkeypatch.setattr(n8n_client, "trigger_workflow", boom)
    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    detail = client.get(f"/analyses/{aid}", headers=customer_a).json()
    assert detail["status"] == "failed"
    assert detail["error"]["code"] == "N8N_UNAVAILABLE"


def test_retry_failed_analysis_creates_new_run(client, customer_a, monkeypatch, fake_n8n):
    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    run1 = run_id_of(client, customer_a, aid)
    signed_callback(client, {"analysis_id": aid, "run_id": run1, "event": "failed", "error": {"code": "X", "message": "y"}})
    r = client.post(f"/analyses/{aid}/retry", headers=customer_a)
    assert r.status_code == 202
    assert r.json()["latest_workflow_run"]["attempt"] == 2  # response reflects the new run
    detail = client.get(f"/analyses/{aid}", headers=customer_a).json()
    assert detail["latest_workflow_run"]["attempt"] == 2 and detail["status"] == "running"
    # a late callback from the old run is ignored
    late = signed_callback(client, {"analysis_id": aid, "run_id": run1, "event": "completed", "report": sample_report()})
    assert late.json()["outcome"] == "ignored_stale_run"
    # retrying a non-failed analysis is refused
    assert client.post(f"/analyses/{aid}/retry", headers=customer_a).status_code == 409


def test_invalid_llm_output_is_auto_retried_once_then_fails(client, customer_a, fake_n8n):
    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    bad = sample_report()
    bad["competitor_profiles"] = bad["competitor_profiles"][:1]

    # 1st unreadable answer: the backend starts attempt 2 by itself (n8n triggered again)
    r = signed_callback(client, {"analysis_id": aid, "run_id": run_id_of(client, customer_a, aid), "event": "completed", "report": bad})
    assert r.json()["outcome"] == "auto_retry"
    detail = client.get(f"/analyses/{aid}", headers=customer_a).json()
    assert detail["status"] == "running" and detail["latest_workflow_run"]["attempt"] == 2
    assert len(fake_n8n) == 2 and fake_n8n[1]["attempt"] == 2

    # 2nd consecutive unreadable answer: no endless loop, the analysis fails with a clear code
    r = signed_callback(
        client,
        {"analysis_id": aid, "run_id": run_id_of(client, customer_a, aid), "event": "failed",
         "error": {"code": "LLM_OUTPUT_INVALID", "message": "Model output is not valid JSON", "node": "Parse & ground LLM output"}},
    )
    assert r.json()["outcome"] == "failed"
    detail = client.get(f"/analyses/{aid}", headers=customer_a).json()
    assert detail["status"] == "failed" and detail["error"]["code"] == "LLM_OUTPUT_INVALID"
    assert len(fake_n8n) == 2


def test_auto_retry_can_succeed(client, customer_a):
    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    signed_callback(
        client,
        {"analysis_id": aid, "run_id": run_id_of(client, customer_a, aid), "event": "failed",
         "error": {"code": "LLM_OUTPUT_INVALID", "message": "not valid JSON", "node": "Parse & ground LLM output"}},
    )
    complete_analysis(client, customer_a, aid)
    detail = client.get(f"/analyses/{aid}", headers=customer_a).json()
    assert detail["status"] == "completed" and detail["latest_workflow_run"]["attempt"] == 2


def test_callback_signature_required(client, customer_a):
    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    run_id = run_id_of(client, customer_a, aid)
    payload = {"analysis_id": aid, "run_id": run_id, "event": "completed", "report": sample_report()}
    assert signed_callback(client, payload, secret="wrong-secret").status_code == 401
    assert signed_callback(client, payload, ts=int(time.time()) - 3600).status_code == 401  # replayed/expired
    assert signed_callback(client, payload, tamper=True).status_code == 401  # body modified after signing
    unsigned = client.post("/internal/n8n/callback", json=payload)
    assert unsigned.status_code == 401
    assert client.get(f"/analyses/{aid}", headers=customer_a).json()["status"] == "running"


def test_callback_run_must_belong_to_analysis(client, customer_a, customer_b):
    a = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    b = client.post("/analyses", json=analysis_body(company="Beta Co", recipient="manager-b@example.com"), headers=customer_b).json()["id"]
    run_b = run_id_of(client, customer_b, b)
    # a (validly signed) callback cannot attach run B's result to analysis A
    r = signed_callback(client, {"analysis_id": a, "run_id": run_b, "event": "completed", "report": sample_report()})
    assert r.status_code == 409
    r = signed_callback(client, {"analysis_id": new_uuid(), "run_id": run_b, "event": "completed"})
    assert r.status_code == 404


def test_terminal_state_is_final(client, customer_a):
    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    complete_analysis(client, customer_a, aid)
    run_id = run_id_of(client, customer_a, aid)
    r = signed_callback(client, {"analysis_id": aid, "run_id": run_id, "event": "failed", "error": {"code": "X", "message": "late"}})
    assert r.json()["outcome"] == "ignored_already_terminal"
    assert client.get(f"/analyses/{aid}", headers=customer_a).json()["status"] == "completed"


def test_stale_run_detected_by_execution_poll(client, customer_a, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.core.database import SessionLocal
    from app.models import Analysis, WorkflowRun

    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    db = SessionLocal()
    a = db.get(Analysis, aid)
    old = datetime.now(UTC) - timedelta(minutes=5)
    a.updated_at = old
    run = db.query(WorkflowRun).filter_by(analysis_id=a.id).one()
    run.triggered_at = old
    db.commit()
    db.close()
    monkeypatch.setattr(analyses_service.n8n_client, "get_execution_status", lambda eid: "crashed")  # MOCK n8n API
    detail = client.get(f"/analyses/{aid}", headers=customer_a).json()
    assert detail["status"] == "failed"
    assert detail["error"]["code"] == "WORKFLOW_EXECUTION_FAILED"


def test_hard_timeout(client, customer_a, monkeypatch):
    from app.core.config import get_settings

    aid = client.post("/analyses", json=analysis_body(), headers=customer_a).json()["id"]
    monkeypatch.setattr(get_settings(), "analysis_timeout_seconds", 0)
    detail = client.get(f"/analyses/{aid}", headers=customer_a).json()
    assert detail["status"] == "failed" and detail["error"]["code"] == "WORKFLOW_TIMEOUT"
