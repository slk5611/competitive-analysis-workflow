# API reference

Interactive OpenAPI docs: <http://localhost:8000/docs>. All customer endpoints need `Authorization: Bearer <access_token>` from `/auth/login`.

Errors always use one format:

```json
{"error": {"code": "GMAIL_NOT_CONNECTED", "message": "No Gmail account is connected for this customer", "details": {}}}
```

## Auth

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/auth/register` | `{email, password (≥8), name}` | 201 customer · 409 `EMAIL_ALREADY_REGISTERED` |
| POST | `/auth/login` | `{email, password}` | 200 `{access_token, token_type, expires_in}` · 401 `INVALID_CREDENTIALS` |
| GET | `/auth/me` | none | 200 customer |

## Gmail connection

| Method | Path | Notes |
|---|---|---|
| GET | `/gmail/connect` | 200 `{authorization_url, expires_in}`. Open the URL in a browser. 503 `GMAIL_OAUTH_NOT_CONFIGURED` if no Google client is set up |
| GET | `/gmail/callback` | Google redirects here (`code`, `state`). Returns an HTML confirmation page. No bearer token: the customer is resolved from `state` |
| GET | `/gmail/status` | `{connected, status: active\|needs_reauth\|not_connected, sender_email, scopes, connected_at, last_error}`. Never returns tokens |
| DELETE | `/gmail/connection` | Revokes the token at Google and deletes it locally |

## Analyses

### `POST /analyses` → 202

```json
{
  "company": {"name": "Plausible Analytics", "website": "https://plausible.io", "description": "optional"},
  "competitors": [
    {"name": "Fathom Analytics", "website": "https://usefathom.com"},
    {"name": "Simple Analytics", "website": "https://www.simpleanalytics.com"}
  ],
  "priorities": ["pricing", "positioning"],
  "recipient_email": "manager-a@example.com"
}
```

Rules:
- `company` needs a `website` or a `description`.
- Exactly 2 competitors, each with a public http(s) website.
- `priorities` must be a subset of `pricing, features, positioning, target_customers, go_to_market, strengths_weaknesses`.
- Unknown fields (including `customer_id`) → 422.

### `GET /analyses/{id}` → 200

```json
{
  "id": "…", "status": "queued|running|completed|failed", "progress": "Analysing 14 source pages with gemini/gemini-3.6-flash",
  "error": null,
  "report_available": true, "report_url": "http://localhost:8000/analyses/…/report",
  "email_delivery_status": "not_requested|sending|sent|failed",
  "latest_workflow_run": {"attempt": 1, "workflow_name": "competitive-analysis", "n8n_execution_id": "42", "status": "completed"},
  "email_deliveries": [ … ],
  "company": {…}, "competitors": […], "priorities": […], "recipient_email": "…",
  "created_at": "…", "started_at": "…", "completed_at": "…"
}
```

The analysis status and `email_delivery_status` are independent: for example, `completed` + `failed`.

| Method | Path | Notes |
|---|---|---|
| GET | `/analyses` | The caller's analyses only (summary list) |
| GET | `/analyses/{id}/report` | `format=json` (default: structured report + markdown) · `format=markdown` · `format=html`. 409 `REPORT_NOT_READY` while running, 404 `REPORT_NOT_AVAILABLE` if failed |
| POST | `/analyses/{id}/retry` | Re-runs a failed analysis (new workflow run) → 202 |
| POST | `/analyses/{id}/send-email` | Optional body `{"recipient_email": "override@example.com"}`. The sender cannot be chosen. 201 = Gmail confirmed (returns delivery with `provider_message_id`). On failure: 409/422/502 with `details.email_delivery` (status `failed`) and `details.analysis_status` |
| GET | `/analyses/{id}/email-deliveries` | Delivery history |

Another customer's analysis id returns 404 on every endpoint.

## Internal (n8n → backend)

`POST /internal/n8n/callback`. Headers: `X-Timestamp`, `X-Signature = hex(HMAC-SHA256(N8N_CALLBACK_SECRET, "{ts}.{raw body}"))`. Body: `{analysis_id, run_id, execution_id, event: running|progress|completed|failed, progress?, error?{code,message,node}, report?, llm?}`. Returns 401 on a bad or expired signature, and 409 if `run_id` doesn't belong to the analysis.

## curl walkthrough

```bash
B=http://localhost:8000
curl -s -X POST $B/auth/register -H 'content-type: application/json' \
  -d '{"email":"customer-a@example.com","password":"a-strong-pass","name":"Customer A"}'
TOKEN=$(curl -s -X POST $B/auth/login -H 'content-type: application/json' \
  -d '{"email":"customer-a@example.com","password":"a-strong-pass"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

curl -s $B/gmail/connect -H "authorization: Bearer $TOKEN"        # open authorization_url in a browser
curl -s $B/gmail/status  -H "authorization: Bearer $TOKEN"

ID=$(curl -s -X POST $B/analyses -H "authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d @samples/customer_a_request.json | python3 -c 'import sys,json;print(json.load(sys.stdin)["id"])')
./scripts/poll_analysis.sh "$TOKEN" "$ID"
curl -s "$B/analyses/$ID/report?format=markdown" -H "authorization: Bearer $TOKEN"
curl -s -X POST $B/analyses/$ID/send-email -H "authorization: Bearer $TOKEN"
```
