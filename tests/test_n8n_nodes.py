"""Unit tests for the n8n Code-node JavaScript, run outside n8n via
tests/n8n/harness.mjs (n8n globals are stubbed). Skipped if Node.js is absent."""
import hashlib
import hmac
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HARNESS = ROOT / "tests" / "n8n" / "harness.mjs"
FIXTURES = ROOT / "tests" / "n8n" / "fixtures"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def run(fixture: dict, tmp_path) -> dict:
    f = tmp_path / "fx.json"
    f.write_text(json.dumps(fixture))
    out = subprocess.run(["node", str(HARNESS), str(f)], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


def _verify_fixture(body: dict, secret="s3cret", sign_with="s3cret", ts=None):
    raw = json.dumps(body, separators=(",", ":"))
    stamp = str(ts or int(time.time()))
    sig = hmac.new(sign_with.encode(), f"{stamp}.{raw}".encode(), hashlib.sha256).hexdigest()
    return {
        "file": "01_verify_request.js",
        "env": {"CA_WEBHOOK_SECRET": secret},
        "rawBody": raw,
        "input": [{"headers": {"x-timestamp": stamp, "x-signature": sig}}],
    }


VALID = {
    "analysis_id": "6f1c2a4e-1111-4a2b-9c3d-000000000001",
    "run_id": "6f1c2a4e-1111-4a2b-9c3d-000000000002",
    "company": {"name": "Acme", "website": "https://acme.example.com"},
    "competitors": [{"name": "B", "website": "https://b.example.com"}, {"name": "C", "website": "https://c.example.com"}],
    "priorities": ["pricing"],
}


def test_verify_accepts_valid_signature(tmp_path):
    res = run(_verify_fixture(VALID), tmp_path)
    out = res["output"][0]
    assert out["ok"] is True
    assert [t["entity"] for t in out["request"]["targets"]] == ["company", "competitor_1", "competitor_2"]


def test_verify_rejects_bad_signature_and_old_timestamp(tmp_path):
    assert run(_verify_fixture(VALID, sign_with="wrong"), tmp_path)["output"][0] == {"ok": False, "status": 401, "message": "Invalid signature"}
    old = run(_verify_fixture(VALID, ts=int(time.time()) - 3600), tmp_path)["output"][0]
    assert old["status"] == 401


def test_verify_rejects_invalid_payload(tmp_path):
    bad = dict(VALID, competitors=[VALID["competitors"][0]])
    out = run(_verify_fixture(bad), tmp_path)["output"][0]
    assert out["ok"] is False and out["status"] == 400 and "two competitors" in out["message"]


def test_parse_and_ground_flags_unsupported_claims(tmp_path):
    fixture = json.loads((FIXTURES / "parse_gemini_flawed.json").read_text())
    res = run(fixture, tmp_path)
    assert res["ok"], res
    out = res["output"][0]
    rep = out["report"]
    facts = {f["text"]: f for f in rep["company_profile"]["key_facts"] + rep["competitor_profiles"][0]["key_facts"]}
    assert facts["Plans start from $15/month"]["verification"] == "verified"  # $15 appears in cited page
    assert facts["Has 50,000 paying customers"]["verification"] == "unverified"  # number not in source
    assert facts["Is open source"]["source_ids"] == []  # S99 does not exist
    cells = rep["comparison_table"][0]
    assert cells["competitor_1"]["status"] == "verified"
    assert cells["competitor_2"]["status"] == "unverified"  # invented $999
    assert all(s["url"].startswith("https://") for s in rep["sources"])  # canonical sources from research
    assert [r["priority"] for r in rep["recommendations"]] == [1, 2]
    assert out["grounding"]["unverified_numbers"] == 2


def test_parse_rejects_non_json(tmp_path):
    fixture = json.loads((FIXTURES / "parse_gemini_flawed.json").read_text())
    fixture["input"] = [{"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "Sorry, I cannot help."}]}}]}]
    res = run(fixture, tmp_path)
    assert res["ok"] is False and res["error"].startswith("LLM_OUTPUT_INVALID")


def test_parse_repairs_stray_bracket(tmp_path):
    fixture = json.loads((FIXTURES / "parse_gemini_flawed.json").read_text())
    part = fixture["input"][0]["candidates"][0]["content"]["parts"][0]
    raw = part["text"].strip().removeprefix("```json").removesuffix("```")
    text = json.dumps(json.loads(raw), indent=2)
    assert '\n  "recommendations"' in text
    part["text"] = text.replace(',\n  "recommendations"', '\n  ],\n  "recommendations"', 1)
    res = run(fixture, tmp_path)
    assert res["ok"], res
    assert [r["priority"] for r in res["output"][0]["report"]["recommendations"]] == [1, 2]


def test_parse_reports_claude_refusal(tmp_path):
    fixture = json.loads((FIXTURES / "parse_gemini_flawed.json").read_text())
    fixture["nodes"]["Build LLM request"] = [{"provider": "anthropic", "model": "claude-opus-5-5"}]
    fixture["input"] = [{"stop_reason": "refusal", "stop_details": {"category": "cyber"}, "content": []}]
    res = run(fixture, tmp_path)
    assert res["ok"] is False and res["error"].startswith("LLM_REFUSED")


def test_failed_callback_maps_error_and_signs(tmp_path):
    fixture = {
        "file": "08_callback_failed.js",
        "prelude": True,
        "prevNode": "LLM: Gemini",
        "env": {"CA_CALLBACK_SECRET": "cb-secret", "CA_BACKEND_BASE_URL": "http://backend:8000"},
        "input": [{"error": {"message": "Forbidden - perhaps check your credentials? key=AIzaSyDUMMYDUMMYDUMMYDUMMY123"}}],
        "nodes": {"Verify signature & validate": [{"request": {"analysis_id": "a1", "run_id": "r1", "callback_path": "/internal/n8n/callback"}}]},
    }
    res = run(fixture, tmp_path)
    assert res["ok"], res
    sent = res["sent"][0]
    body = json.loads(sent["body"])
    assert sent["url"] == "http://backend:8000/internal/n8n/callback"
    assert body["event"] == "failed" and body["error"]["code"] == "LLM_API_ERROR"
    assert "AIza" not in sent["body"]  # key-like strings scrubbed
    expected = hmac.new(b"cb-secret", f"{sent['headers']['x-timestamp']}.{sent['body']}".encode(), hashlib.sha256).hexdigest()
    assert sent["headers"]["x-signature"] == expected


def test_failed_callback_extracts_provider_message(tmp_path):
    google_body = json.dumps({"error": {"code": 404, "message": "This model is no longer available.", "status": "NOT_FOUND"}})
    fixture = {
        "file": "08_callback_failed.js",
        "prelude": True,
        "prevNode": "LLM: Gemini",
        "env": {"CA_CALLBACK_SECRET": "cb-secret", "CA_BACKEND_BASE_URL": "http://backend:8000"},
        # n8n's HTTP Request node string-encodes the provider's JSON body inside its message
        "input": [{"error": {"message": f"404 - {json.dumps(google_body)}"}}],
        "nodes": {"Verify signature & validate": [{"request": {"analysis_id": "a1", "run_id": "r1", "callback_path": "/internal/n8n/callback"}}]},
    }
    res = run(fixture, tmp_path)
    body = json.loads(res["sent"][0]["body"])
    assert body["error"]["code"] == "LLM_API_ERROR"
    assert body["error"]["message"].startswith("HTTP 404: This model is no longer available.")
