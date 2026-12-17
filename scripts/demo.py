"""End-to-end demo against the running backend, n8n, LLM and Gmail.

    python scripts/demo.py customers      # 1. register/login Customer A and B
    python scripts/demo.py connect        # 2. print Gmail consent URLs; open each in a browser
    python scripts/demo.py analyse        # 3. both customers submit different analyses (same workflow)
    python scripts/demo.py isolation      # 4. check A cannot read or use B's data or Gmail
    python scripts/demo.py email          # 5. send each report from its own Gmail to its recipient
    python scripts/demo.py failures       # 6. failure cases (research failure + email delivery failure)
    python scripts/demo.py all            # 3-6 in sequence (after 1-2 are done)

Recipients come from DEMO_RECIPIENT_A / DEMO_RECIPIENT_B (inboxes you control).
Customer passwords are generated once and kept in demo-output/.state.json (git-ignored).
"""
import json
import os
import secrets
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "demo-output"
STATE = OUT / ".state.json"
BASE = os.environ.get("API_BASE_URL", "http://localhost:8000")
CUSTOMERS = {
    "A": {"email": "customer-a@demo.example.com", "name": "Customer A (Plausible team)", "sample": "customer_a_request.json"},
    "B": {"email": "customer-b@demo.example.com", "name": "Customer B (Buttondown team)", "sample": "customer_b_request.json"},
}

api = httpx.Client(base_url=BASE, timeout=60)


def banner(text: str) -> None:
    print("\n" + "=" * 78 + f"\n{text}\n" + "=" * 78)


def show(label: str, resp: httpx.Response) -> dict:
    try:
        body = resp.json()
    except ValueError:
        body = {"raw": resp.text[:300]}
    print(f"{label}: HTTP {resp.status_code}")
    print("  " + json.dumps(body, indent=2, default=str).replace("\n", "\n  ")[:3000])
    return body


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state: dict) -> None:
    OUT.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2))
    os.chmod(STATE, 0o600)


def token(state: dict, who: str) -> dict:
    c = state["customers"][who]
    r = api.post("/auth/login", json={"email": c["email"], "password": c["password"]})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# --------------------------------------------------------------------------- steps
def step_customers() -> None:
    banner("1. Register / log in Customer A and Customer B")
    state = load_state()
    state.setdefault("customers", {})
    for who, c in CUSTOMERS.items():
        entry = state["customers"].get(who) or {"email": c["email"], "password": secrets.token_urlsafe(16)}
        r = api.post("/auth/register", json={"email": entry["email"], "password": entry["password"], "name": c["name"]})
        if r.status_code not in (201, 409):
            show(f"register {who}", r)
            sys.exit(1)
        state["customers"][who] = entry
        me = api.get("/auth/me", headers=token(state, who)).json()
        print(f"Customer {who}: id={me['id']} email={me['email']}")
    save_state(state)


def step_connect() -> None:
    banner("2. Connect each customer's OWN Gmail account (OAuth 2.0)")
    state = load_state()
    for who in CUSTOMERS:
        h = token(state, who)
        status = api.get("/gmail/status", headers=h).json()
        if status.get("connected"):
            print(f"Customer {who}: already connected as sender {status['sender_email']}")
            continue
        r = api.get("/gmail/connect", headers=h)
        if r.status_code != 200:
            show(f"connect {who}", r)
            continue
        print(f"\nCustomer {who}: open this URL and sign in with Gmail account {who}:\n{r.json()['authorization_url']}\n")
    print("After consenting in the browser, run:  python scripts/demo.py connect   (shows the connected senders)")


def wait_for(h: dict, analysis_id: str, label: str) -> dict:
    last = None
    for _ in range(180):
        d = api.get(f"/analyses/{analysis_id}", headers=h).json()
        line = f"  [{label}] {d['status']:9} | {d['progress']}"
        if line != last:
            print(line)
            last = line
        if d["status"] in ("completed", "failed"):
            return d
        time.sleep(5)
    raise SystemExit(f"{label}: timed out")


def step_analyse() -> None:
    banner("3. Both customers submit DIFFERENT analyses through the SAME backend + n8n workflow")
    state = load_state()
    recipients = {"A": os.environ.get("DEMO_RECIPIENT_A"), "B": os.environ.get("DEMO_RECIPIENT_B")}
    started = {}
    for who, c in CUSTOMERS.items():
        body = json.loads((ROOT / "samples" / c["sample"]).read_text())
        if recipients[who]:
            body["recipient_email"] = recipients[who]
        r = api.post("/analyses", json=body, headers=token(state, who))
        d = show(f"Customer {who} POST /analyses", r)
        started[who] = d["id"]
    for who, aid in started.items():
        h = token(state, who)
        d = wait_for(h, aid, f"Customer {who}")
        run = d["latest_workflow_run"] or {}
        print(f"  Customer {who}: analysis={aid} status={d['status']} workflow={run.get('workflow_name')} n8n_execution={run.get('n8n_execution_id')} error={d['error']}")
        state.setdefault("analyses", {})[who] = aid
        if d["status"] == "completed":
            folder = OUT / f"customer_{who.lower()}"
            folder.mkdir(parents=True, exist_ok=True)
            rep = api.get(f"/analyses/{aid}/report", headers=h).json()
            (folder / "report.json").write_text(json.dumps(rep["report"], indent=2))
            (folder / "report.md").write_text(rep["markdown"])
            (folder / "report.html").write_text(api.get(f"/analyses/{aid}/report?format=html", headers=h).text)
            print(f"  saved {folder.relative_to(ROOT)}/report.(json|md|html)  sources={len(rep['report']['sources'])}")
    save_state(state)


def step_isolation() -> None:
    banner("4. Isolation: Customer A tries to reach Customer B's data and email connection")
    state = load_state()
    ha = token(state, "A")
    b_id = state["analyses"]["B"]
    show("A -> GET B's analysis", api.get(f"/analyses/{b_id}", headers=ha))
    show("A -> GET B's report", api.get(f"/analyses/{b_id}/report", headers=ha))
    show("A -> POST send-email on B's analysis", api.post(f"/analyses/{b_id}/send-email", headers=ha, json={}))
    a_id = state["analyses"]["A"]
    show("A -> send own report but try to choose a sender", api.post(f"/analyses/{a_id}/send-email", headers=ha, json={"sender_email": "x"}))
    show("A -> create analysis with forged customer_id", api.post("/analyses", headers=ha, json={"customer_id": "b", "company": {"name": "x", "website": "https://x.com"}, "competitors": [], "recipient_email": "a@b.co"}))
    ids_a = [x["id"] for x in api.get("/analyses", headers=ha).json()]
    print(f"A's list contains B's analysis? {b_id in ids_a}")
    print(f"A's Gmail status: {api.get('/gmail/status', headers=ha).json().get('sender_email')}")
    print(f"B's Gmail status: {api.get('/gmail/status', headers=token(state, 'B')).json().get('sender_email')}")


def step_email() -> None:
    banner("5. Send each report FROM the customer's own Gmail TO the customer's chosen recipient")
    state = load_state()
    for who in CUSTOMERS:
        h = token(state, who)
        aid = state["analyses"][who]
        d = show(f"Customer {who} POST /analyses/{aid}/send-email", api.post(f"/analyses/{aid}/send-email", headers=h))
        if d.get("status") == "sent":
            print(f"  => FROM {d['sender_email']}  TO {d['recipient_email']}  gmail_message_id={d['provider_message_id']}")
        detail = api.get(f"/analyses/{aid}", headers=h).json()
        print(f"  analysis status={detail['status']} | email_delivery_status={detail['email_delivery_status']}")


def step_failures() -> None:
    banner("6a. Failure: research finds no public evidence (unreachable sites) -> analysis failed")
    state = load_state()
    ha = token(state, "A")
    body = json.loads((ROOT / "samples" / "failure_unreachable_sites.json").read_text())
    aid = show("POST /analyses (unreachable sites)", api.post("/analyses", json=body, headers=ha))["id"]
    d = wait_for(ha, aid, "failure")
    print(f"  status={d['status']} error={d['error']}")
    show("GET report of failed analysis", api.get(f"/analyses/{aid}/report", headers=ha))

    banner("6b. Failure: email delivery rejected while the analysis stays COMPLETED")
    a_id = state["analyses"]["A"]
    sender = api.get("/gmail/status", headers=ha).json().get("sender_email")
    if sender:
        show("send-email with recipient == sender (rejected before Gmail)", api.post(f"/analyses/{a_id}/send-email", headers=ha, json={"recipient_email": sender}))
    d = api.get(f"/analyses/{a_id}", headers=ha).json()
    print(f"  analysis status={d['status']} | latest email_delivery_status={d['email_delivery_status']}")
    for e in d["email_deliveries"]:
        print(f"   - delivery {e['id'][:8]} status={e['status']:6} to={e['recipient_email']} error={e['error_code']} gmail_id={e['provider_message_id']}")


STEPS = {
    "customers": step_customers,
    "connect": step_connect,
    "analyse": step_analyse,
    "isolation": step_isolation,
    "email": step_email,
    "failures": step_failures,
}

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    if cmd == "all":
        for name in ("analyse", "isolation", "email", "failures"):
            STEPS[name]()
    elif cmd in STEPS:
        STEPS[cmd]()
    else:
        print(__doc__)
