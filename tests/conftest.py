"""Test setup.

Tests use a separate PostgreSQL database (<DB>_test). The n8n trigger, Google
OAuth and the Gmail API are mocked here (monkeypatch / respx). The live
services are exercised by scripts/demo.py.
"""
import json
import os
import time
import uuid
from pathlib import Path

import pytest


def _load_dotenv() -> None:
    env = Path(__file__).resolve().parent.parent / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))


_load_dotenv()
_base = os.environ["DATABASE_URL"]
TEST_DB_URL = _base.rsplit("/", 1)[0] + "/" + _base.rsplit("/", 1)[1].split("?")[0] + "_test"
os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ["GOOGLE_CLIENT_ID"] = "test-client-id.apps.googleusercontent.com"
os.environ["GOOGLE_CLIENT_SECRET"] = "test-client-secret"
os.environ["N8N_API_KEY"] = ""

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.core.config import get_settings  # noqa: E402

get_settings.cache_clear()


def _ensure_test_database() -> None:
    url = make_url(TEST_DB_URL)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database})
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()


_ensure_test_database()

from fastapi.testclient import TestClient  # noqa: E402

import app.models  # noqa: E402,F401
from app.core.database import Base, engine  # noqa: E402
from app.core.security import hmac_sign  # noqa: E402
from app.main import app  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def clean_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def fake_n8n(monkeypatch):
    """MOCK: replaces the real n8n webhook call. Records payloads."""
    from app.services import n8n_client

    calls = []

    def _trigger(payload, attempts=3):
        calls.append(payload)
        return n8n_client.TriggerResult(execution_id=str(1000 + len(calls)))

    monkeypatch.setattr(n8n_client, "trigger_workflow", _trigger)
    return calls


def register_and_login(client, email: str, name: str = "Test Customer") -> dict:
    r = client.post("/auth/register", json={"email": email, "password": "correct-horse-1", "name": name})
    assert r.status_code == 201, r.text
    r = client.post("/auth/login", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def customer_a(client):
    return register_and_login(client, "customer-a@example.com", "Customer A")


@pytest.fixture
def customer_b(client):
    return register_and_login(client, "customer-b@example.com", "Customer B")


def analysis_body(company="Acme Analytics", recipient="manager-a@example.com", **kw) -> dict:
    body = {
        "company": {"name": company, "website": "https://acme.example.com", "description": "Web analytics"},
        "competitors": [
            {"name": "Rival One", "website": "https://rival-one.example.com"},
            {"name": "Rival Two", "website": "https://rival-two.example.com"},
        ],
        "priorities": ["pricing", "features"],
        "recipient_email": recipient,
    }
    body.update(kw)
    return body


def sample_report() -> dict:
    return json.loads((FIXTURES / "sample_report.json").read_text())


def signed_callback(client, payload: dict, *, ts: int | None = None, secret: str | None = None, tamper: bool = False):
    raw = json.dumps(payload).encode()
    stamp = str(ts if ts is not None else int(time.time()))
    sig = hmac_sign(stamp, raw, secret)
    if tamper:
        raw = raw.replace(b"completed", b"failed") if b"completed" in raw else raw + b" "
    return client.post(
        "/internal/n8n/callback",
        content=raw,
        headers={"content-type": "application/json", "x-timestamp": stamp, "x-signature": sig},
    )


def run_id_of(client, headers, analysis_id) -> str:
    return client.get(f"/analyses/{analysis_id}", headers=headers).json()["latest_workflow_run"]["id"]


def complete_analysis(client, headers, analysis_id) -> None:
    run_id = run_id_of(client, headers, analysis_id)
    r = signed_callback(
        client,
        {
            "analysis_id": analysis_id,
            "run_id": run_id,
            "event": "completed",
            "execution_id": "1001",
            "report": sample_report(),
            "llm": {"provider": "test", "model": "fixture"},
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["outcome"] == "completed"


def new_uuid() -> str:
    return str(uuid.uuid4())
