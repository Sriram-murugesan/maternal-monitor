"""Generates the importable n8n workflow JSON files in ./workflows.

    python3 n8n/build_workflows.py

The workflows call the API through $env.API_BASE with the $env.INTERNAL_TOKEN header
(see docker-compose.yml; N8N_BLOCK_ENV_ACCESS_IN_NODE=false is required).
"""
import json
import uuid
from pathlib import Path

OUT = Path(__file__).parent / "workflows"
NS = uuid.UUID("6f1c1d3e-6a53-4c4e-9f7e-0d6b8c2f5a10")


def nid(name: str) -> str:
    return str(uuid.uuid5(NS, name))


def http(name, path, body_expr, pos, timeout=30000, retry=True):
    node = {
        "parameters": {
            "method": "POST",
            "url": f"={{{{ $env.API_BASE }}}}{path}",
            "sendHeaders": True,
            "headerParameters": {"parameters": [{"name": "X-Internal-Token", "value": "={{ $env.INTERNAL_TOKEN }}"}]},
            "sendBody": True,
            "specifyBody": "json",
            "jsonBody": f"={{{{ JSON.stringify({body_expr}) }}}}",
            "options": {"timeout": timeout},
        },
        "id": nid(name), "name": name, "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2, "position": pos,
    }
    if retry:
        node.update({"retryOnFail": True, "maxTries": 3, "waitBetweenTries": 2000})
    return node


def if_node(name, left, right, pos):
    return {
        "parameters": {
            "conditions": {
                "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose"},
                "conditions": [{"id": nid(name + "c"), "leftValue": left, "rightValue": right,
                                "operator": {"type": "string", "operation": "equals"}}],
                "combinator": "and",
            },
            "options": {},
        },
        "id": nid(name), "name": name, "type": "n8n-nodes-base.if", "typeVersion": 2, "position": pos,
    }


def respond(name, body_expr, pos):
    return {
        "parameters": {"respondWith": "json", "responseBody": f"={{{{ JSON.stringify({body_expr}) }}}}", "options": {}},
        "id": nid(name), "name": name, "type": "n8n-nodes-base.respondToWebhook", "typeVersion": 1.1, "position": pos,
    }


def note(name, content, pos, w=360, h=220, color=None):
    params = {"content": content, "width": w, "height": h}
    if color:
        params["color"] = color
    return {"parameters": params, "id": nid(name), "name": name, "type": "n8n-nodes-base.stickyNote",
            "typeVersion": 1, "position": pos}


def link(conns, src, dst, out=0):
    main = conns.setdefault(src, {"main": []})["main"]
    while len(main) <= out:
        main.append([])
    main[out].append({"node": dst, "type": "main", "index": 0})


def intake_workflow():
    CTX, RAG, AGENT = "Load Context + Red-flag Rules", "RAG: Retrieve Guidelines (Qdrant)", "Gemini Agent: Assess Risk"
    ROUTE, BOT, RESP_BOT = "Route by Risk Level", "Low Risk: AI Chatbot Reply", "Respond: Auto-answered"
    REVIEW, RESP_REV = "Medium/High: Create Physician Review", "Respond: Pending Review"
    WAIT, NOTIFY, ESC, PAGE = ("Wait for Physician Decision (HITL)", "Notify Patient (SMS)",
                               "Escalated?", "Page On-call Obstetrician")
    nodes = [
        note("Note: Overview", "## Maternal intake & agentic triage\n\n1. Load patient context + deterministic red-flag rules\n"
             "2. RAG: semantic search of guideline corpus in Qdrant (Gemini embeddings)\n"
             "3. Gemini agent analyses case (tool calls: guideline search, history, BP trend)\n"
             "4. Safety floor: AI may escalate but never downgrade the rule level\n"
             "5. **low** -> AI chatbot reply\n6. **medium/high** -> physician review; execution **waits** "
             "until the physician decides in the dashboard (human-in-the-loop)", [-60, -320], 520, 260),
        note("Note: HITL", "### Human-in-the-loop\nThe review stores `$execution.resumeUrl`. When a physician "
             "approves / edits / escalates in the dashboard, the API POSTs the decision to that URL and this "
             "execution continues.", [1180, 420], 420, 160, 5),
        {"parameters": {"httpMethod": "POST", "path": "maternal-intake", "responseMode": "responseNode", "options": {}},
         "id": nid("Check-in Webhook"), "name": "Check-in Webhook", "type": "n8n-nodes-base.webhook",
         "typeVersion": 2, "position": [0, 0], "webhookId": nid("intake-webhook")},
        http(CTX, "/api/internal/context", "{ submission_id: $json.body.submission_id }", [220, 0]),
        http(RAG, "/api/internal/retrieve", "{ query: $json.retrieval_query, k: 5 }", [440, 0]),
        http(AGENT, "/api/internal/assess",
             f"{{ submission_id: $('{CTX}').item.json.submission_id, guidelines: $json.results }}", [660, 0],
             timeout=180000, retry=False),
        if_node(ROUTE, "={{ $json.route }}", "chatbot", [880, 0]),
        http(BOT, "/api/internal/route/chatbot", f"{{ submission_id: $('{AGENT}').item.json.submission_id }}", [1100, -140]),
        respond(RESP_BOT, f"{{ status: 'auto_responded', route: 'chatbot', level: $('{AGENT}').item.json.final_level }}",
                [1320, -140]),
        http(REVIEW, "/api/internal/route/review",
             f"{{ submission_id: $('{AGENT}').item.json.submission_id, resume_url: $execution.resumeUrl }}", [1100, 140]),
        respond(RESP_REV, f"{{ status: 'pending_review', route: 'physician_review', review_id: $json.review_id, "
                          f"priority: $json.priority, level: $('{AGENT}').item.json.final_level }}", [1320, 140]),
        {"parameters": {"resume": "webhook", "httpMethod": "POST", "options": {}},
         "id": nid(WAIT), "name": WAIT, "type": "n8n-nodes-base.wait", "typeVersion": 1.1,
         "position": [1540, 140], "webhookId": nid("hitl-wait")},
        http(NOTIFY, "/api/internal/notify",
             "{ channel: 'sms', entity: 'review', review_id: $json.body.review_id, patient_id: $json.body.patient_id, "
             "decision: $json.body.decision, final_level: $json.body.final_level, physician: $json.body.physician }",
             [1760, 140]),
        if_node(ESC, f"={{{{ $('{WAIT}').item.json.body.decision }}}}", "escalate", [1980, 140]),
        http(PAGE, "/api/internal/notify",
             f"{{ channel: 'pager', entity: 'review', review_id: $('{WAIT}').item.json.body.review_id, "
             f"patient_id: $('{WAIT}').item.json.body.patient_id, message: 'Escalated maternal case - see dashboard' }}",
             [2200, 60]),
    ]
    c = {}
    link(c, "Check-in Webhook", CTX); link(c, CTX, RAG); link(c, RAG, AGENT); link(c, AGENT, ROUTE)
    link(c, ROUTE, BOT, 0); link(c, BOT, RESP_BOT)
    link(c, ROUTE, REVIEW, 1); link(c, REVIEW, RESP_REV); link(c, RESP_REV, WAIT); link(c, WAIT, NOTIFY)
    link(c, NOTIFY, ESC); link(c, ESC, PAGE, 0)
    return {"name": "Maternal Intake & Agentic Triage", "nodes": nodes, "connections": c, "active": False,
            "settings": {"executionOrder": "v1", "saveManualExecutions": True}, "pinData": {}, "tags": []}


def monitoring_workflow():
    SCAN, SPLIT, SEV, PAGE, DIGEST = ("Population Monitoring Scan", "Split New Alerts", "High Severity?",
                                      "Page Care Team", "Queue Nurse Outreach")
    nodes = [
        note("Note: Monitoring", "## Continuous patient monitoring\nEvery 6 hours: missed check-ins, rising BP "
             "trends, overdue urgent reviews (SLA), due dates within 14 days. New alerts appear on the dashboard; "
             "high severity pages the care team.", [-60, -260], 460, 180),
        {"parameters": {"rule": {"interval": [{"field": "hours", "hoursInterval": 6}]}},
         "id": nid("Every 6 Hours"), "name": "Every 6 Hours", "type": "n8n-nodes-base.scheduleTrigger",
         "typeVersion": 1.2, "position": [0, 0]},
        {"parameters": {}, "id": nid("Run Scan Now"), "name": "Run Scan Now", "type": "n8n-nodes-base.manualTrigger",
         "typeVersion": 1, "position": [0, 180]},
        http(SCAN, "/api/internal/monitoring/scan", "{}", [220, 0]),
        {"parameters": {"jsCode": "return ($input.first().json.new_alerts || []).map(a => ({ json: a }));"},
         "id": nid(SPLIT), "name": SPLIT, "type": "n8n-nodes-base.code", "typeVersion": 2, "position": [440, 0]},
        if_node(SEV, "={{ $json.severity }}", "high", [660, 0]),
        http(PAGE, "/api/internal/notify", "{ channel: 'pager', entity: 'alert', alert_id: $json.alert_id, "
             "patient_id: $json.patient_id, kind: $json.kind, detail: $json.detail }", [880, -100]),
        http(DIGEST, "/api/internal/notify", "{ channel: 'nurse_worklist', entity: 'alert', alert_id: $json.alert_id, "
             "patient_id: $json.patient_id, kind: $json.kind, detail: $json.detail }", [880, 100]),
    ]
    c = {}
    link(c, "Every 6 Hours", SCAN); link(c, "Run Scan Now", SCAN); link(c, SCAN, SPLIT); link(c, SPLIT, SEV)
    link(c, SEV, PAGE, 0); link(c, SEV, DIGEST, 1)
    return {"name": "Maternal Patient Monitoring (Scheduled)", "nodes": nodes, "connections": c, "active": False,
            "settings": {"executionOrder": "v1"}, "pinData": {}, "tags": []}


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for fname, wf in [("01_intake_triage.json", intake_workflow()), ("02_monitoring.json", monitoring_workflow())]:
        wf["id"] = nid(wf["name"])[:16].replace("-", "")
        (OUT / fname).write_text(json.dumps(wf, indent=2))
        print("wrote", OUT / fname)
