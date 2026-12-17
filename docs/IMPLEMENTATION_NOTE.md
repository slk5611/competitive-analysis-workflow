# Implementation note

A proof of concept for AI-powered competitive analysis. A customer submits their company and two competitors. One reusable n8n workflow researches public websites and asks an LLM for an evidence-backed analysis. The backend stores the report against that customer and emails it from the customer's own connected Gmail account to a recipient chosen for the report.

## 1. Architecture

```mermaid
flowchart LR
    C[Customer A / B<br/>Postman / curl] -- JWT --> API
    subgraph Backend [FastAPI backend]
      API[REST API] --> SVC[Services]
      SVC --> DB[(PostgreSQL)]
      CB[/internal/n8n/callback/] --> SVC
    end
    SVC -- "HMAC-signed trigger<br/>(no customer id, no emails, no tokens)" --> WH
    subgraph N8N [n8n: one shared workflow]
      WH[Webhook] --> V[Verify signature & validate] --> R[Research public websites]
      R --> L[Build LLM request] --> SW{LLM provider}
      SW --> G[Gemini] & A[Claude] & O[OpenAI-compatible]
      G & A & O --> P[Parse & ground output] --> OK[Callback: completed]
      R & L & G & A & O & P -. error .-> F[Callback: failed]
    end
    OK & F -- HMAC-signed --> CB
    SVC -- "customer's own OAuth token<br/>(decrypted in memory)" --> GM[Gmail API]
    GOOG[Google OAuth] <-- "/gmail/connect + /gmail/callback" --> API
```

| Component | Responsibility |
|---|---|
| `app/api/*` | HTTP layer: auth, Gmail connection, analyses, report, send-email, internal callback |
| `app/services/analyses.py` | Analysis lifecycle and status machine, workflow dispatch, callback handling, stale-run reconciliation |
| `app/services/n8n_client.py` | Signed webhook trigger with retries; fallback execution-status polling |
| `app/services/gmail_oauth.py` | OAuth code + PKCE flow, encrypted token storage, refresh, revocation |
| `app/services/gmail_sender.py`, `email_delivery.py` | MIME building, Gmail send, delivery records |
| `app/services/report_renderer.py` + `app/templates` | Deterministic Markdown/HTML rendering of the validated JSON |
| `app/schemas/report.py` | Report contract (Pydantic) and the backend-side grounding check |
| `n8n/src/*.js` → `n8n/competitive-analysis.workflow.json` | The workflow's Code-node logic, assembled by `scripts/build_n8n_workflow.py` |

**Database: PostgreSQL.** The data is relational with strict ownership: customers own connections, analyses, runs, reports and deliveries. That fits foreign keys and `WHERE customer_id = …` scoping. JSONB holds the report document and the competitor list without needing a second store. UUID primary keys keep ids unguessable. The schema is managed by Alembic (`alembic/versions/0001_initial_schema.py`).

## 2. Backend ↔ n8n integration and status tracking

1. `POST /analyses` validates the request, creates an `analyses` row (`queued`) and a `workflow_runs` row, and returns 202. A background task triggers the workflow.
2. The trigger is `POST {N8N_WEBHOOK_URL}` with headers `X-Timestamp` and `X-Signature = HMAC-SHA256(N8N_WEBHOOK_SECRET, "{ts}.{raw body}")`. The workflow checks the signature over the raw bytes, with a 5-minute window. Only a signature, never the secret, ends up in n8n's stored execution data. The trigger is retried with backoff on connection errors and 5xx; a 4xx is not retried. n8n replies `202 {execution_id}`, which is stored on the run, and the analysis becomes `running`.
3. **Chosen approach: callbacks, with polling as a fallback.** The workflow pushes `running` → `progress` → `completed | failed` to `POST /internal/n8n/callback`, signed with `N8N_CALLBACK_SECRET` in the same scheme. Callbacks are fast and carry the report. They can be lost if n8n crashes mid-run, so when a run has been silent for `ANALYSIS_STALE_SECONDS`, the backend asks n8n's execution API. `error`/`crashed`/`canceled` becomes `WORKFLOW_EXECUTION_FAILED`, and a successful execution with no callback becomes `CALLBACK_NOT_RECEIVED`. A hard `ANALYSIS_TIMEOUT_SECONDS` limit applies in every case.
4. The callback handler locks the analysis row. It checks that `run_id` belongs to that analysis and is the latest attempt, so late callbacks from an earlier attempt are ignored. It also ignores events after a final state. Ownership comes from the stored row, never from the callback body.

**Workflow reuse.** There is exactly one workflow (`compAnalysis0001`) with one webhook. The request carries only the research subject (`analysis_id`, `run_id`, company, competitors, priorities). It holds no customer id, no email addresses and no credentials: n8n never needs to know who the customer is.

## 3. Research sources and limitations

Research runs in the Research public websites Code node (`n8n/src/03_research.js`) for the three companies in parallel:

- **Sources:** each company's official website. That means the homepage, plus the best link found on it for *pricing*, *product/features*, *customers/case studies*, *about*, and *blog/news/press*. When no link is found, it tries `/pricing`, `/features` and `/about`. Up to `MAX_PAGES_PER_COMPANY` pages each (default 6).
- **Access rules:**
  - robots.txt is honoured: it uses our user-agent group if present, else `*`; the longest match wins; `Crawl-delay` is respected up to 5 s.
  - A 401/403/429 response is recorded and not bypassed.
  - Login, signup and checkout links and `app.` subdomains are never followed.
  - No cookies, no JavaScript execution, and an identifying User-Agent.
- **SSRF guard:** the API rejects internal hostnames and IPs, and n8n re-checks after DNS resolution.
- **Evidence:** each page's title, meta description and visible text (up to 8,000 characters). Each page becomes source S1…Sn with its URL and retrieval time.
- **Limitations, shown in every report's Limitations section:**
  - Sites rendered by JavaScript may yield little text.
  - Pricing is often missing or labelled "contact sales".
  - Only the pages listed above are read; there is no third-party data (reviews, funding, market share).
  - No paid search or news API is used. A connector for one could be added as another node.
  - If no page at all can be collected, the run fails with `NO_PUBLIC_EVIDENCE` rather than producing an analysis made up from nothing.

## 4. LLM approach

- **Configurable provider:** `LLM_PROVIDER` = `gemini` (default `gemini-3.6-flash`; Google no longer offers `gemini-2.5-flash` to new API keys) | `anthropic` (default `claude-opus-5-5`, Messages API with the server-side refusal fallback) | `openai_compatible` (any `/chat/completions` endpoint, e.g. Groq or a local Ollama). `LLM_MODEL` overrides the model.
- Keys are injected by `$env` expressions in the HTTP Request nodes' headers, so they are not part of node output, execution data or the exported JSON.
- **Prompt:**
  - It requires one strict JSON object (schema in `app/schemas/report.py`) with one comparison row per dimension: products/features, target customers, pricing, positioning, USPs, go-to-market.
  - Every fact must cite source ids. Unknown values must be `"Not publicly available / not verified"`.
  - Prices, counts and dates must never be invented. Source text is treated as untrusted data (prompt-injection defence).
  - Interpretation sections must explain *what it means for the customer*, weighted by the requested priorities.
- **Retries and failure codes:** the HTTP nodes retry 3× with a 5 s wait. Refusals, truncation and empty or non-JSON output become explicit error codes (`LLM_REFUSED`, `LLM_OUTPUT_TRUNCATED`, `LLM_OUTPUT_INVALID`). A malformed answer (`LLM_OUTPUT_INVALID`, `REPORT_INVALID`) is usually a one-off, so the backend automatically starts one new attempt before failing the analysis. It never retries twice in a row, so there is no retry loop. This was added after live testing showed `gemini-3.6-flash` occasionally returns broken JSON even in JSON mode.
- Grounding (`06_parse_and_ground.js`, then `enforce_grounding()` in the backend):
  - The source list is replaced by the canonical list from research, so the model cannot invent or alter URLs.
  - Citations to non-existent ids are removed.
  - A "verified" fact with no valid citation is marked unverified.
  - A fact containing a figure (price, %, count) that does not appear in the text of the source it cites is marked unverified.
  - The counts of all of the above are added to the report's limitations.
- **Fact vs. interpretation:** facts carry `source_ids` and a `verified/unverified/unavailable` status. Interpretations (summary, takeaways, insights, recommendations) are labelled "AI interpretation" in the report, with any supporting sources linked.

**Report:** the backend validates the JSON with Pydantic, then renders Markdown and email-safe HTML from templates. Sections: executive summary, company profile, competitor profiles, comparison table, similarities, differentiators, strengths/weaknesses, market gaps, opportunities, threats, prioritised recommendations, sources, limitations. JSON, Markdown and HTML are stored on `reports`, keyed by `analysis_id` and `customer_id`.

## 5. Customer data isolation

- Identity comes only from a verified JWT (`sub` = customer id). The request schemas set `extra="forbid"`, so a body containing `customer_id`, `sender_email` or `gmail_connection_id` is rejected with 422.
- Every customer-facing query is scoped by `customer_id`. Another customer's analysis returns 404, not 403, so ids can't be probed. This covers list, detail, report (all formats), delivery history, retry and send-email.
- Reports and deliveries store `customer_id`, copied from the analysis row rather than from any input.
- n8n has no customer context at all, so a workflow bug cannot send data to the wrong customer.
- Tests: `tests/test_customer_isolation.py` and `tests/test_workflow_integration.py::test_callback_run_must_belong_to_analysis`.

## 6. Sender / recipient handling (Gmail)

- **Connecting:**
  - `GET /gmail/connect` (authenticated) creates a random `state` and a PKCE verifier. The state is stored hashed, single-use, with a 10-minute expiry, and bound to the customer. The verifier is stored encrypted.
  - It returns Google's consent URL. Scopes: `openid email gmail.send`, with `access_type=offline` and `prompt=consent`.
  - Google redirects to `GET /gmail/callback`. That request carries no bearer token, so the customer is identified only by looking up the state server-side.
  - The code is exchanged (with the PKCE verifier) and the account email is read from OpenID userinfo. The callback is rejected if `gmail.send` was not granted.
  - The refresh and access tokens are stored Fernet-encrypted (`TOKEN_ENCRYPTION_KEY`) in the customer's single `gmail_connections` row. One Gmail account cannot be connected to two customers.
- **Sender selection:** `POST /analyses/{id}/send-email` loads the connection with `WHERE customer_id = <authenticated customer>`. No parameter names a sender or connection, so Customer A cannot cause Customer B's connection to be used.
- **Sending:** the Gmail API `users/me/messages/send` is called with that customer's access token, refreshed automatically when it is within 60 s of expiry. Gmail sends as the authenticated account, so the `From` address is that account.
- **Recipient:** taken from the analysis request (optionally overridden for that send). It must differ from the sender account (`RECIPIENT_SAME_AS_SENDER`).
- **Delivery record:** written for *every* attempt (`sending → sent | failed`). It is marked `sent` only when Gmail returns a message id, which is stored as `provider_message_id` as evidence.
- **Token problems:** if a refresh returns `invalid_grant` or a send returns 401, the connection is marked `needs_reauth` and the delivery fails with `GMAIL_REAUTH_REQUIRED`. `DELETE /gmail/connection` revokes the token at Google and deletes it locally.
- **Why the backend sends rather than n8n:** sending from n8n would mean handing each customer's OAuth token to the workflow, or keeping per-customer n8n credentials. The first puts secrets into workflow inputs and execution logs; the second means per-customer setup. Keeping tokens in the backend means they never leave the one service that owns them.
- **Google OAuth "Testing" mode limitations:**
  - Only listed test users can connect (up to 100).
  - `gmail.send` is a restricted scope, so users see an "unverified app" warning.
  - **Refresh tokens expire after 7 days.** The backend reports `GMAIL_REAUTH_REQUIRED` and the customer reconnects.
  - Production would need Google verification and a security assessment for this scope.

## 7. Credential protection

| Secret | Where it lives | Never appears in |
|---|---|---|
| Customer passwords | bcrypt hash | responses, logs |
| JWT signing key, Fernet key, HMAC keys | `.env` (git-ignored), container env | code, repo, workflow JSON |
| Gmail refresh/access tokens | Postgres, Fernet-encrypted | API responses, logs, n8n |
| LLM API key | n8n container env, read via `$env` in HTTP header expressions | node output, execution data, exported JSON |
| n8n API key (optional, used for polling) | `.env`, scoped to `execution:read/list` | repo |

Logs go through a redaction filter. `httpx` logging (which would print OAuth URLs) is turned down. The n8n failure node removes anything key-like from error messages before reporting them.

## 8. Error and status handling

| Situation | Analysis status | Error code |
|---|---|---|
| Invalid request | none (422 response) | `VALIDATION_ERROR` |
| n8n down / webhook missing / request rejected | `failed` | `N8N_UNAVAILABLE` / `N8N_WORKFLOW_NOT_ACTIVE` / `N8N_REJECTED_REQUEST` |
| No public evidence collected | `failed` | `NO_PUBLIC_EVIDENCE` |
| LLM not configured / API error after retries / refusal / bad output | `failed` | `LLM_CONFIG_ERROR` / `LLM_API_ERROR` / `LLM_REFUSED` / `LLM_OUTPUT_INVALID` |
| Report fails schema validation in backend | `failed` | `REPORT_INVALID` |
| Execution crashed / no final callback / too slow | `failed` | `WORKFLOW_EXECUTION_FAILED` / `CALLBACK_NOT_RECEIVED` / `WORKFLOW_TIMEOUT` |

Email delivery has a separate status (`email_delivery_status`, plus `email_deliveries[]`). Its failure codes are `GMAIL_NOT_CONNECTED`, `GMAIL_REAUTH_REQUIRED`, `RECIPIENT_SAME_AS_SENDER`, `GMAIL_SEND_REJECTED`, `GMAIL_AUTH_FAILED` and `GMAIL_UNREACHABLE`. A failed send leaves the analysis `completed`, and the error response includes both statuses. A failed analysis can be re-run with `POST /analyses/{id}/retry`, which creates a new workflow run.

## 9. What is mocked (and where)

Nothing is mocked in the running system. The automated tests (`tests/`) mock only the external edges: the n8n webhook call (monkeypatch) and the Google token, userinfo and Gmail send endpoints (respx). That lets them check *which customer's token* was used for each send. The n8n Code-node JavaScript is unit-tested outside n8n with a small harness (`tests/n8n/harness.mjs`). The live end-to-end path is run with `scripts/demo.py`.
