# Competitive Analysis PoC: FastAPI + n8n + LLM + per-customer Gmail

A customer submits their company/product and two competitors. One reusable n8n workflow researches the companies' public websites, compares them, and has an LLM produce an evidence-backed report (structured JSON + Markdown/HTML, with source URLs). The Python backend triggers and tracks that workflow, stores each report against the right customer, and emails it from that customer's own connected Gmail account to a separate recipient chosen for the report.

- Design, isolation, credential handling and error model: [docs/IMPLEMENTATION_NOTE.md](docs/IMPLEMENTATION_NOTE.md)
- Endpoints and examples: [docs/API.md](docs/API.md) (and the OpenAPI UI at `/docs`)
- Google OAuth setup and Testing-mode limits: [docs/GMAIL_SETUP.md](docs/GMAIL_SETUP.md)
- Postman collection: [postman/competitive-analysis.postman_collection.json](postman/competitive-analysis.postman_collection.json)

| Layer | Choice |
|---|---|
| Backend | Python 3.11+, FastAPI, SQLAlchemy 2, Alembic |
| Database | PostgreSQL 16 (Docker) |
| Automation | Self-hosted n8n 3.6.5 (Docker), one workflow: [n8n/competitive-analysis.workflow.json](n8n/competitive-analysis.workflow.json) |
| LLM | Configurable: Gemini (default), Anthropic Claude, or any OpenAI-compatible API |
| Email | Gmail API, OAuth 2.0 (authorization code + PKCE), one connection per customer |

## Repository layout

```
app/
  api/            auth, gmail, analyses, internal (n8n callback) routers
  core/           settings, DB, security (JWT, bcrypt, Fernet, HMAC), errors, log redaction
  models/         SQLAlchemy models (customers, oauth_states, gmail_connections, analyses,
                  workflow_runs, reports, email_deliveries)
  schemas/        request/response + report contract (Pydantic)
  services/       analyses lifecycle, n8n client, Gmail OAuth, Gmail sender, email delivery, renderer
  templates/      report.md.j2 / report.html
alembic/          migrations
n8n/src/*.js      Code-node sources  ->  scripts/build_n8n_workflow.py  ->  n8n/competitive-analysis.workflow.json
scripts/          setup_n8n.sh, demo.py, poll_analysis.sh
samples/          sample requests for Customer A / Customer B / a failure case
tests/            pytest suite (+ tests/n8n harness for the workflow JavaScript)
postman/          Postman collection
docs/             implementation note, API reference, Gmail setup
```

## Setup

Prerequisites: Docker with Compose, Python 3.11+, Node.js (only for the workflow unit tests), and a Google account for the OAuth client.

```bash
# 1. Configuration
cp .env.example .env
#   fill in the values; generate secrets with:
python3 -c "import secrets; print(secrets.token_urlsafe(48))"                                  # JWT/N8N secrets
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"     # TOKEN_ENCRYPTION_KEY
#   (keep DATABASE_URL's password equal to POSTGRES_PASSWORD)

# 2. Python environment
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt

# 3. Infrastructure: PostgreSQL (host port 5434) + n8n (http://localhost:5678)
docker compose up -d

# 4. Database schema
.venv/bin/alembic upgrade head

# 5. n8n: builds the workflow JSON, imports it, publishes it, and checks the webhook is live
#    (set N8N_OWNER_EMAIL / N8N_OWNER_PASSWORD in .env to also create the n8n UI login)
./scripts/setup_n8n.sh

# 6. Backend (0.0.0.0 so the n8n container can reach the callback URL via host.docker.internal)
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Check it: `curl localhost:8000/health` → `{"status":"ok","database":"ok","gmail_oauth_configured":true}`.

**n8n execution polling (optional, recommended).** In the n8n UI, go to *Settings → n8n API → Create API key*, with scopes `execution:read` and `execution:list`. Put it in `N8N_API_KEY`. The backend uses it only to detect runs that crashed without sending a callback.

**Changing the LLM:** set `LLM_PROVIDER`, `LLM_API_KEY` (and optionally `LLM_MODEL`, `LLM_BASE_URL`) in `.env`, then `docker compose up -d n8n`. The key is passed only into the n8n container.

### Environment variables

Names only; values belong in your local `.env`, which is git-ignored.

| Variable | Used by | Purpose |
|---|---|---|
| `APP_ENV`, `APP_BASE_URL` | backend | Environment name; base URL used in `report_url` |
| `DATABASE_URL` | backend, Alembic | SQLAlchemy URL (`postgresql+psycopg://…`) |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST_PORT` | docker compose | Database container |
| `JWT_SECRET`, `JWT_EXPIRES_MINUTES` | backend | Customer access tokens |
| `TOKEN_ENCRYPTION_KEY` | backend | Fernet key encrypting Gmail OAuth tokens at rest |
| `N8N_WEBHOOK_URL` | backend | The shared workflow's webhook |
| `N8N_WEBHOOK_SECRET` | backend + n8n | HMAC key for backend → n8n triggers |
| `N8N_CALLBACK_SECRET` | backend + n8n | HMAC key for n8n → backend callbacks |
| `N8N_BACKEND_BASE_URL` | n8n | How n8n reaches the backend (`http://host.docker.internal:8000`) |
| `N8N_API_URL`, `N8N_API_KEY` | backend | Optional execution-status polling fallback |
| `ANALYSIS_STALE_SECONDS`, `ANALYSIS_TIMEOUT_SECONDS` | backend | When to poll a silent run / hard timeout |
| `N8N_ENCRYPTION_KEY`, `N8N_OWNER_EMAIL`, `N8N_OWNER_PASSWORD` | n8n | n8n's own encryption key and local UI login |
| `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`, `LLM_BASE_URL` | n8n | LLM selection and key |
| `RESEARCH_USER_AGENT`, `MAX_PAGES_PER_COMPANY` | n8n | Crawler identity and page budget |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` | backend | Gmail OAuth client |

## Connecting customers' email accounts

See [docs/GMAIL_SETUP.md](docs/GMAIL_SETUP.md). In short: create a Web OAuth client with the redirect URI `http://localhost:8000/gmail/callback` and add both sender Gmail accounts as test users. Then call `GET /gmail/connect` as each customer and open the returned URL in a browser, signing in with *that customer's* Gmail account. The backend links the Google account to whichever customer started the flow, using the server-side OAuth `state`.

## Sample API requests

Request bodies are in [samples/](samples/); every endpoint is listed in [docs/API.md](docs/API.md).

```bash
B=http://localhost:8000

# register and log in
curl -s -X POST $B/auth/register -H 'Content-Type: application/json' \
  -d '{"email":"customer-a@example.com","password":"a-strong-password","name":"Customer A"}'
TOKEN=$(curl -s -X POST $B/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"customer-a@example.com","password":"a-strong-password"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

# connect Gmail: open the returned authorization_url in a browser
curl -s $B/gmail/connect -H "Authorization: Bearer $TOKEN"
curl -s $B/gmail/status  -H "Authorization: Bearer $TOKEN"

# start an analysis (202) and poll it
ID=$(curl -s -X POST $B/analyses -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d @samples/customer_a_request.json | python3 -c 'import sys,json;print(json.load(sys.stdin)["id"])')
curl -s $B/analyses/$ID -H "Authorization: Bearer $TOKEN"

# read the report, then email it from the customer's own Gmail
curl -s $B/analyses/$ID/report -H "Authorization: Bearer $TOKEN"
curl -s -X POST $B/analyses/$ID/send-email -H "Authorization: Bearer $TOKEN"

# retry a failed analysis
curl -s -X POST $B/analyses/$ID/retry -H "Authorization: Bearer $TOKEN"
```

## Demonstration

```bash
export DEMO_RECIPIENT_A=you+manager-a@example.com   # inboxes you control,
export DEMO_RECIPIENT_B=you+manager-b@example.com   # different from the two Gmail senders
.venv/bin/python scripts/demo.py customers    # register Customer A and B
.venv/bin/python scripts/demo.py connect      # open the two consent URLs (Gmail A, Gmail B)
.venv/bin/python scripts/demo.py analyse      # A and B submit different analyses -> same workflow
.venv/bin/python scripts/demo.py isolation    # A tries to read/use B's report and connection -> 404/422
.venv/bin/python scripts/demo.py email        # A's report from Gmail A to recipient A; B likewise
.venv/bin/python scripts/demo.py failures     # research failure + email delivery failure
```

Reports are saved to `demo-output/customer_{a,b}/report.{json,md,html}`. Evidence for the sender selection: the `send-email` response (`sender_email`, `recipient_email`, `provider_message_id`), the "Sent" folder of each Gmail account, and the recipient inboxes. In n8n's *Executions* list, both analyses appear as executions of the same workflow.

Postman: import the collection and set `recipientA`/`recipientB`. Then run the folders in order: Auth → Gmail (open the URLs) → Analyses (poll status) → Email → Isolation → Failure cases.

## Tests

```bash
.venv/bin/pytest -q
```

The suite uses its own database (`<POSTGRES_DB>_test`). It covers:
- validation and authentication
- customer isolation
- the backend ↔ n8n contract (signed callbacks, replay/tamper rejection, stale runs, retries, timeouts)
- Gmail OAuth (state handling, scope check, account uniqueness)
- sender selection: asserts which customer's token, `From` and `To` were used for each send
- email delivery status, kept separate from analysis status
- the workflow's JavaScript (signature verification, grounding, failure mapping), run via `tests/n8n/harness.mjs`

External HTTP calls (n8n webhook, Google, Gmail) are mocked only in these automated tests. The running system and `scripts/demo.py` use the real services.

## Status and failure model (summary)

`queued → running → completed | failed`, with a stable `error.code` (e.g. `N8N_UNAVAILABLE`, `NO_PUBLIC_EVIDENCE`, `LLM_API_ERROR`, `LLM_OUTPUT_INVALID`, `WORKFLOW_TIMEOUT`). Email delivery has its own status (`not_requested | sending | sent | failed`), recorded per attempt, and an email is marked `sent` only once Gmail returns a message id. See [the implementation note](docs/IMPLEMENTATION_NOTE.md#8-error-and-status-handling) for the full table.

## Limitations

- Research uses each company's own public website only: no paid search/news API and no JavaScript rendering. Coverage gaps are listed in every report.
- Google OAuth in Testing mode limits connections to listed test users and expires refresh tokens after 7 days (handled as `GMAIL_REAUTH_REQUIRED`).
- Single-process PoC: workflow dispatch uses FastAPI background tasks. Production would use a job queue (e.g. Celery/RQ) and a reverse proxy with TLS for the OAuth callback.
