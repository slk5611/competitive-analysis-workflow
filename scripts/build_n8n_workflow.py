"""Build n8n/competitive-analysis.workflow.json from the Code-node sources in n8n/src.

The output contains no credentials; secrets are read from $env at run time.

    python scripts/build_n8n_workflow.py
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "n8n" / "src"
OUT = ROOT / "n8n" / "competitive-analysis.workflow.json"

WORKFLOW_ID = "compAnalysis0001"
WEBHOOK_ID = "5d6c2b8e-6c1f-4f7e-9d2a-3c1e0a9b7f11"


def js(name: str, prelude: bool = False) -> str:
    code = (SRC / name).read_text()
    if prelude:
        code = (SRC / "_callback_prelude.js").read_text() + "\n" + code
    return code


def code_node(name: str, file: str, pos: tuple[int, int], *, prelude: bool = False, error_output: bool = False) -> dict:
    node = {
        "parameters": {"mode": "runOnceForAllItems", "jsCode": js(file, prelude)},
        "id": f"node-{file.split('_')[0]}-{name[:12].replace(' ', '-').lower()}",
        "name": name,
        "type": "n8n-nodes-base.code",
        "typeVersion": 2,
        "position": list(pos),
    }
    if error_output:
        node["onError"] = "continueErrorOutput"
    return node


def llm_http_node(name: str, pos: tuple[int, int], headers: list[tuple[str, str]]) -> dict:
    return {
        "parameters": {
            "method": "POST",
            "url": "={{ $json.url }}",
            "sendHeaders": True,
            "headerParameters": {"parameters": [{"name": k, "value": v} for k, v in headers]},
            "sendBody": True,
            "specifyBody": "json",
            "jsonBody": "={{ JSON.stringify($json.body) }}",
            "options": {"timeout": 300000},
        },
        "id": f"node-llm-{name.split(': ')[1].lower().replace(' ', '-')}",
        "name": name,
        "type": "n8n-nodes-base.httpRequest",
        "typeVersion": 4.2,
        "position": list(pos),
        "retryOnFail": True,
        "maxTries": 3,
        "waitBetweenTries": 5000,
        "onError": "continueErrorOutput",
    }


def sticky(name: str, content: str, pos: tuple[int, int], w: int, h: int, color: int = 7) -> dict:
    return {
        "parameters": {"content": content, "height": h, "width": w, "color": color},
        "id": f"note-{name.lower().replace(' ', '-')}",
        "name": name,
        "type": "n8n-nodes-base.stickyNote",
        "typeVersion": 1,
        "position": list(pos),
    }


def provider_rule(key: str) -> dict:
    return {
        "conditions": {
            "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict"},
            "conditions": [
                {
                    "id": f"rule-{key}",
                    "leftValue": "={{ $json.provider }}",
                    "rightValue": key,
                    "operator": {"type": "string", "operation": "equals"},
                }
            ],
            "combinator": "and",
        },
        "renameOutput": True,
        "outputKey": key,
    }


def build() -> dict:
    nodes = [
        {
            "parameters": {
                "httpMethod": "POST",
                "path": "competitive-analysis",
                "responseMode": "responseNode",
                "options": {"rawBody": True},
            },
            "id": "node-webhook",
            "name": "Analysis request (webhook)",
            "type": "n8n-nodes-base.webhook",
            "typeVersion": 2,
            "position": [0, 300],
            "webhookId": WEBHOOK_ID,
        },
        code_node("Verify signature & validate", "01_verify_request.js", (220, 300)),
        {
            "parameters": {
                "conditions": {
                    "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict"},
                    "conditions": [
                        {
                            "id": "cond-ok",
                            "leftValue": "={{ $json.ok }}",
                            "rightValue": "",
                            "operator": {"type": "boolean", "operation": "true", "singleValue": True},
                        }
                    ],
                    "combinator": "and",
                },
                "options": {},
            },
            "id": "node-if-valid",
            "name": "Valid request?",
            "type": "n8n-nodes-base.if",
            "typeVersion": 2,
            "position": [440, 300],
        },
        {
            "parameters": {
                "respondWith": "json",
                "responseBody": "={{ JSON.stringify({ accepted: true, analysis_id: $json.request.analysis_id, run_id: $json.request.run_id, execution_id: $execution.id }) }}",
                "options": {"responseCode": 202},
            },
            "id": "node-respond-accepted",
            "name": "Respond 202 Accepted",
            "type": "n8n-nodes-base.respondToWebhook",
            "typeVersion": 1.1,
            "position": [660, 200],
        },
        {
            "parameters": {
                "respondWith": "json",
                "responseBody": "={{ JSON.stringify({ accepted: false, message: $json.message }) }}",
                "options": {"responseCode": "={{ $json.status }}"},
            },
            "id": "node-respond-rejected",
            "name": "Respond rejected",
            "type": "n8n-nodes-base.respondToWebhook",
            "typeVersion": 1.1,
            "position": [660, 420],
        },
        code_node("Callback: running", "02_callback_running.js", (880, 200), prelude=True),
        code_node("Research public websites", "03_research.js", (1100, 200), error_output=True),
        code_node("Build LLM request", "05_build_llm_request.js", (1320, 180), prelude=True, error_output=True),
        {
            "parameters": {
                "rules": {"values": [provider_rule("gemini"), provider_rule("anthropic"), provider_rule("openai_compatible")]},
                "options": {"fallbackOutput": "extra"},
            },
            "id": "node-switch-provider",
            "name": "LLM provider",
            "type": "n8n-nodes-base.switch",
            "typeVersion": 3.2,
            "position": [1540, 180],
        },
        llm_http_node(
            "LLM: Gemini",
            (1780, 0),
            [("x-goog-api-key", "={{ $env.CA_LLM_API_KEY }}"), ("content-type", "application/json")],
        ),
        llm_http_node(
            "LLM: Anthropic Claude",
            (1780, 180),
            [
                ("x-api-key", "={{ $env.CA_LLM_API_KEY }}"),
                ("anthropic-version", "2026-10-21"),
                ("anthropic-beta", "server-side-fallback-2026-07-01"),
                ("content-type", "application/json"),
            ],
        ),
        llm_http_node(
            "LLM: OpenAI-compatible",
            (1780, 360),
            [("Authorization", "=Bearer {{ $env.CA_LLM_API_KEY }}"), ("content-type", "application/json")],
        ),
        code_node("Parse & ground LLM output", "06_parse_and_ground.js", (2020, 180), error_output=True),
        code_node("Callback: completed", "07_callback_completed.js", (2240, 160), prelude=True),
        code_node("Callback: failed", "08_callback_failed.js", (2020, 560), prelude=True),
        sticky(
            "About this workflow",
            "## Competitive analysis\n"
            "One workflow for all customers. The backend sends a signed request with the analysis id, "
            "run id, company, two competitors and priorities (no customer id, emails or credentials).\n\n"
            "Status goes back to the backend as signed callbacks: running, progress, completed or failed.\n\n"
            "Secrets are read from environment variables, so this export contains none.",
            (-40, -140),
            620,
            300,
            6,
        ),
        sticky(
            "Research & grounding",
            "### Research\nPublic pages only. Follows robots.txt and skips login pages. "
            "Each page becomes a numbered source (S1, S2, ...).\n\n"
            "### LLM\nProvider set by `CA_LLM_PROVIDER`, retried up to 3 times.\n\n"
            "### Grounding\nUnknown citations are dropped. Facts or figures not found in the cited "
            "text are marked unverified.",
            (1080, -200),
            640,
            300,
            4,
        ),
        sticky(
            "Error handling",
            "### Failures\nAny failing step goes to Callback: failed with an error code. "
            "If n8n stops, the backend notices through polling or its timeout.",
            (1700, 520),
            300,
            240,
            3,
        ),
    ]

    def link(target: str) -> dict:
        return {"node": target, "type": "main", "index": 0}

    connections = {
        "Analysis request (webhook)": {"main": [[link("Verify signature & validate")]]},
        "Verify signature & validate": {"main": [[link("Valid request?")]]},
        "Valid request?": {"main": [[link("Respond 202 Accepted")], [link("Respond rejected")]]},
        "Respond 202 Accepted": {"main": [[link("Callback: running")]]},
        "Callback: running": {"main": [[link("Research public websites")]]},
        "Research public websites": {"main": [[link("Build LLM request")], [link("Callback: failed")]]},
        "Build LLM request": {"main": [[link("LLM provider")], [link("Callback: failed")]]},
        "LLM provider": {
            "main": [
                [link("LLM: Gemini")],
                [link("LLM: Anthropic Claude")],
                [link("LLM: OpenAI-compatible")],
                [link("Callback: failed")],
            ]
        },
        "LLM: Gemini": {"main": [[link("Parse & ground LLM output")], [link("Callback: failed")]]},
        "LLM: Anthropic Claude": {"main": [[link("Parse & ground LLM output")], [link("Callback: failed")]]},
        "LLM: OpenAI-compatible": {"main": [[link("Parse & ground LLM output")], [link("Callback: failed")]]},
        "Parse & ground LLM output": {"main": [[link("Callback: completed")], [link("Callback: failed")]]},
    }

    return {
        "id": WORKFLOW_ID,
        "name": "Competitive Analysis (shared workflow)",
        "nodes": nodes,
        "connections": connections,
        "active": False,
        "settings": {
            "executionOrder": "v1",
            "executionTimeout": 900,
            "saveDataErrorExecution": "all",
            "saveDataSuccessExecution": "all",
            "saveManualExecutions": True,
        },
        "pinData": {},
        "tags": [],
        "meta": {"templateCredsSetupCompleted": True},
    }


if __name__ == "__main__":
    OUT.write_text(json.dumps(build(), indent=2) + "\n")
    print(f"wrote {OUT.relative_to(ROOT)}")
