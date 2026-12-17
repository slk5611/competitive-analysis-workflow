#!/usr/bin/env bash
# Poll an analysis until it reaches a terminal state.
#   ./scripts/poll_analysis.sh <access_token> <analysis_id> [base_url]
set -euo pipefail
TOK=$1; ID=$2; B=${3:-http://localhost:8000}
FMT='import sys,json
d=json.load(sys.stdin); r=d.get("latest_workflow_run") or {}
print("%-9s | %s | exec=%s | email=%s | error=%s" % (d.get("status"), d.get("progress"), r.get("n8n_execution_id"), d.get("email_delivery_status"), d.get("error")))'
for _ in $(seq 1 150); do
  S=$(curl -s "$B/analyses/$ID" -H "authorization: Bearer $TOK")
  echo "$S" | python3 -c "$FMT"
  echo "$S" | grep -q '"status":"\(completed\|failed\)"' && exit 0
  sleep 5
done
echo "timed out waiting" >&2; exit 1
