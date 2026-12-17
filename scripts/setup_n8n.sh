#!/usr/bin/env bash
# Build, import and publish the workflow in the local n8n container. Safe to re-run.
# Needs `docker compose up -d` and a filled-in .env.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

N8N=http://localhost:5678
WF_FILE=n8n/competitive-analysis.workflow.json
WF_ID=compAnalysis0001

echo "==> waiting for n8n"
for _ in $(seq 1 60); do curl -fs "$N8N/healthz" >/dev/null && break; sleep 2; done

echo "==> rebuilding workflow JSON from n8n/src"
.venv/bin/python scripts/build_n8n_workflow.py

if [[ -n "${N8N_OWNER_EMAIL:-}" && -n "${N8N_OWNER_PASSWORD:-}" ]]; then
  echo "==> ensuring n8n owner account exists (UI login: $N8N_OWNER_EMAIL)"
  curl -s -o /dev/null -X POST "$N8N/rest/owner/setup" -H 'content-type: application/json' \
    --data-binary @- <<EOF || true
{"email":"$N8N_OWNER_EMAIL","firstName":"PoC","lastName":"Owner","password":"$N8N_OWNER_PASSWORD"}
EOF
fi

echo "==> importing workflow"
docker cp "$WF_FILE" ca_n8n:/tmp/workflow.json
docker exec ca_n8n n8n import:workflow --input=/tmp/workflow.json
echo "==> publishing (activating) workflow $WF_ID"
docker exec ca_n8n n8n publish:workflow --id="$WF_ID"
# Restart so n8n serves the new version straight away.
docker restart ca_n8n >/dev/null
for _ in $(seq 1 60); do curl -fs "$N8N/healthz" >/dev/null && break; sleep 2; done

echo "==> waiting for webhook to register"
for _ in $(seq 1 30); do
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$N8N/webhook/competitive-analysis" -H 'content-type: application/json' -d '{}')
  [[ "$code" == "401" ]] && { echo "webhook live (unsigned request correctly rejected with 401)"; exit 0; }
  sleep 2
done
echo "webhook did not become active; check 'docker logs ca_n8n'" >&2
exit 1
