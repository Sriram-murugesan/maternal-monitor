# Context for a tutor: my project "Maternal AI Monitor"

**How I want you to help:** I built (with an AI coding assistant) the project described below and I want to understand it deeply. Act as my tutor. Teach me one concept at a time, starting from the big picture and going deeper. Use this project's real names (files, functions, n8n nodes) in your examples. After each topic, ask me 2–3 questions to check I understood, and suggest a small hands-on experiment I can run on the project. Wait for me to say "next" before moving on. If I ask "why", explain the design trade-off and what the alternatives would have been.

---

## 1. What the system does (one paragraph)

An **agentic AI maternal-healthcare monitoring system** using **synthetic patient data only**. Pregnant patients submit check-ins (blood pressure, heart rate, temperature, glucose, weight, fetal movement, symptoms, free-text notes). The system:

1. checks the readings against hard-coded clinical **red-flag rules**,
2. uses **RAG** to retrieve relevant passages from real public guidelines (WHO, India's NHM, PubMed),
3. runs a **Gemini AI agent** that reasons over the case and can call tools,
4. **routes** the case: low risk → an AI chatbot replies to the patient; medium/high risk → a **physician review queue**,
5. the physician approves, edits or escalates (**human-in-the-loop**, HITL), and only then is the patient notified,
6. a scheduled **monitoring scan** watches the whole patient population for missed check-ins, rising BP trends, overdue reviews and upcoming due dates.

**n8n** orchestrates steps 1–5 as a visual workflow. There are separate web **portals** with logins for patients, nurses, doctors and admins.

---

## 2. Tech stack

| Layer | Technology | Why it was chosen |
|---|---|---|
| Backend API | **Python 3 + FastAPI** (served by **uvicorn**), **Pydantic v2** models | Fast to build, automatic request validation, OpenAPI docs at `/docs` |
| Database | **SQLite** (one file, `backend/var/maternal.db`) | Free, zero setup, enough for a demo |
| Vector database | **Qdrant** (embedded/local mode via `qdrant-client`, stored in `backend/var/qdrant`; can also run as a Docker server) | Free, open-source, runs without a server |
| Embeddings | **fastembed** with **BAAI/bge-small-en-v1.5** (384-dim, runs locally on CPU) + a fallback **hashing** lexical embedder | Free and offline; Gemini embeddings were too rate-limited on the free tier for ~3,000 passages |
| LLM | **Google Gemini** (`gemini-2.5-flash`) via the **google-genai** SDK | Free tier, supports function calling and JSON-schema output |
| Workflow orchestration | **n8n** Community Edition 2.x (self-hosted, free), installed with npm, port 5678 | Visual workflows, Webhook + Wait nodes make HITL easy |
| HTTP client | **httpx** | API → n8n calls, corpus downloads |
| Frontend | Plain **HTML + CSS + vanilla JavaScript** (no framework), inline SVG icon sprite | No build step; served by FastAPI itself |
| Auth | Custom: **PBKDF2-SHA256** password hashing, server-side **session tokens** in an HttpOnly cookie | No external auth service needed |
| Tests | **pytest** + FastAPI `TestClient` (65 tests) | Checks rules, routing, HITL and access control |
| Deployment options | `start-local.sh` (local) or `docker-compose.yml` (API + n8n + Qdrant) | |
| Config | `.env` file (`GEMINI_API_KEY`, `INTERNAL_TOKEN`, `EMBED_BACKEND`, …) | Secrets never in code |

---

## 3. Project layout

```
maternal-ai-monitor/
├── backend/
│   ├── app/
│   │   ├── main.py        # FastAPI app factory create_app(), all HTTP routes, role guards
│   │   ├── config.py      # Settings loaded from environment / .env
│   │   ├── db.py          # SQLite schema + Database helper class
│   │   ├── auth.py        # users, password hashing, sessions, lockout, patient access checks
│   │   ├── rules.py       # deterministic red-flag clinical rules (the safety floor)
│   │   ├── rag.py         # chunking, embeddings, Qdrant GuidelineStore, search
│   │   ├── llm.py         # GeminiLLM wrapper: retries, tool-calling agent, JSON output
│   │   ├── agent.py       # the triage agent: context, tools, assess(), safety floor, routing
│   │   ├── workflow.py    # pipeline, n8n hand-off + fallback, HITL decisions, chatbot, monitoring scan
│   │   └── static/        # login.html, portal.html, app.js, styles.css, icons.js
│   ├── scripts/
│   │   ├── build_corpus.py   # downloads WHO/NHM PDFs + PubMed abstracts → chunked JSONL corpus
│   │   ├── seed.py           # creates the 4 synthetic patients + history
│   │   └── create_users.py   # creates demo logins for each role
│   ├── data/sources.json     # list of guideline documents used in RAG
│   └── tests/test_system.py
├── n8n/
│   ├── build_workflows.py            # generates the n8n workflow JSON
│   └── workflows/01_intake_triage.json, 02_monitoring.json
├── docker-compose.yml, start-local.sh, .env.example, README.md, MANUAL_TEST_PLAN.md
```

---

## 4. The RAG knowledge base

**Sources** (`backend/data/sources.json`), all public:
- **WHO:** Antenatal care (2016), Pre-eclampsia/eclampsia (2011), Drug treatment for severe hypertension (2018), Postpartum haemorrhage (2012), Managing complications in pregnancy and childbirth (2017), Iron & folic acid supplementation (2012), Postnatal care (2022).
- **NHM India / MoHFW / NHSRC:** Skilled Attendance at Birth/ANC guidelines (2010), Gestational diabetes (2014), PMSMA, CHO maternal-health training material, CHO pregnancy manual.
- **PubMed:** abstracts fetched through the free NCBI E-utilities API for maternal-health queries.
- Plus a small hand-written "remote monitoring protocol" markdown file.

**Ingestion pipeline** (`scripts/build_corpus.py` → `rag.py`):
1. Download PDFs (cached in `data/raw/`), extract text per page.
2. **Clean** and **chunk**: ~1,400 characters per chunk with 200-character **overlap**, cutting at sentence boundaries.
3. **Filter junk**: drop chunks that are too short, look like tables of contents, reference lists, or number tables.
4. Each chunk keeps metadata: document id, publisher, title, year, page, section → used for **citations**.
5. Result: ~3,000 passages saved as JSONL in `data/corpus/`.
6. On API start, `GuidelineStore.ensure_ingested()` embeds every passage and **upserts** it into Qdrant in batches of 256. Two collections: a dense one (bge-small vectors, cosine distance) and a hash/lexical fallback.

**Retrieval** (`GuidelineStore.search(query, k=5)`):
- Embed the query → ask Qdrant for the top `k×4` nearest passages → **diversify** (max 2 passages per document) → return top `k` with scores and citations.
- The query is built from the case: `rules.retrieval_query()` combines the triggered red flags and symptoms (e.g. "severe hypertension BP 162/112 at 34 weeks headache").

---

## 5. The agent (`app/agent.py` + `app/llm.py`)

`assess(svc, submission_id)` does:

1. **build_context**: loads the submission, the patient profile (age, gestational age, baseline BP, risk factors like chronic hypertension or GDM), the patient's history, and runs `rules.evaluate()`.
2. **RAG retrieve** top 5 guideline passages.
3. **Agent step** (`GeminiLLM.run_agent`): Gemini gets a system prompt + the case + guideline passages and may **call tools** (automatic function calling, max 6 calls):
   - `search_guidelines(query)`: extra RAG searches it decides it needs,
   - `get_patient_history(limit)`: previous check-ins,
   - `get_bp_trend()`: blood-pressure series and change vs baseline.
   Every tool call is recorded in an **agent trace** shown to the doctor.
4. **Structuring step** (`generate_json`): a second Gemini call converts the free-text analysis into a strict **JSON schema** (`AssessmentSchema`): risk_level, risk_score, summary, key_findings, recommended_actions, patient_message, citations.
5. **Safety floor**: `final_level = max(rule_level, ai_level)`. The AI can raise risk but can **never lower** it below what the rules say. If the floor overrides the AI, the patient message is replaced with a safe templated one.
6. **Router**: low → `chatbot`, medium/high → `review`.
7. **Graceful degradation**: if Gemini is unavailable (no key, rate limit after retries with backoff), an **offline rules-based assessment** is used instead, so the system still works.

Why it counts as "agentic": the model decides which tools to call and in what order to gather evidence, rather than answering in one shot.

---

## 6. The red-flag rules (`app/rules.py`)

Deterministic thresholds, each produces a flag with a level:
- BP ≥160/110 → **high** (severe hypertension); BP ≥140/90 → **medium**; systolic ≥20 above personal baseline → flag
- Temperature ≥38.0 °C → high; ≥37.5 → medium
- Glucose ≥200 mg/dL → high; ≥140 → medium
- Reduced/absent fetal movement after 26 weeks → high
- Symptoms like bleeding, severe headache, visual disturbance, fluid leak, contractions before 37 weeks (possible preterm labour) → high/medium
- Sudden weight gain, rising BP trend across recent readings
- **Text scanning** of notes/chat for danger phrases, including **self-harm** language (e.g. "want to die", "can't go on", "hurt my baby")
- Score 0–100 with level floors (medium ≥34, high ≥67).

---

## 7. The n8n workflows

### Workflow 1: "Maternal Intake & Agentic Triage" (webhook-triggered)

```
Check-in Webhook
  → Load Context + Red-flag Rules        (HTTP → POST /api/internal/context)
  → RAG: Retrieve Guidelines (Qdrant)    (HTTP → POST /api/internal/retrieve)
  → Gemini Agent: Assess Risk            (HTTP → POST /api/internal/assess)
  → Route by Risk Level (Switch/IF)
       ├─ low  → Low Risk: AI Chatbot Reply (/api/internal/route/chatbot) → Respond: Auto-answered
       └─ med/high → Medium/High: Create Physician Review (/api/internal/route/review, sends $execution.resumeUrl)
                     → Respond: Pending Review
                     → Wait for Physician Decision (HITL)   ← paused until the doctor decides
                     → Notify Patient (SMS)                  (/api/internal/notify, simulated)
                     → Escalated? → Page On-call Obstetrician
```

- Every HTTP node sends the header `X-Internal-Token: {{ $env.INTERNAL_TOKEN }}`: a shared secret so only n8n can call `/api/internal/*`.
- **HITL mechanism:** the n8n **Wait node** generates a unique `resumeUrl`. The API stores it with the review. When the doctor clicks Approve/Edit/Escalate in the portal, the API saves the decision and POSTs to that `resumeUrl`, which **resumes the paused n8n execution**, and it continues to notification/escalation.

### Workflow 2: "Maternal Patient Monitoring (Scheduled)"

```
Every 6 Hours (Schedule trigger) / Run Scan Now (manual)
  → Population Monitoring Scan (/api/internal/monitoring/scan)
  → Split New Alerts
  → High Severity? → Page Care Team | otherwise → Queue Nurse Outreach
```
The scan creates alerts: `missed_checkin`, `bp_trend`, `review_overdue`, `due_soon` (plus `escalated`, `urgent_review` from triage). Alerts are de-duplicated by a key.

### Reliability: n8n fallback
`workflow.orchestrate()` first POSTs the submission to the n8n webhook. If n8n is down or doesn't finish, it runs the **same pipeline locally in Python** (`run_pipeline`), and logs an `n8n_fallback` audit entry. So n8n is the orchestrator, but not a single point of failure.

---

## 8. End-to-end request flow (one check-in)

1. Patient logs in → `POST /api/auth/login` → server sets HttpOnly cookie `mam_session`.
2. Patient fills the check-in form → `POST /api/submissions` (returns **202 Accepted**; processing runs in a background task).
3. API stores the submission in SQLite → calls `orchestrate()` → n8n webhook.
4. n8n calls back into the API: context → retrieve → assess → route.
5. **Low risk:** the AI's patient message is saved as a chat message; status `auto_responded`.
   **Medium/high:** a review row is created (priority urgent for high), status `pending_review`, it appears in the doctor's queue, and an alert appears for nurses.
6. Doctor opens the review: sees vitals, rule flags, AI summary, key findings, cited guideline passages and the agent trace → Approve & send / Send my edit / Escalate → `POST /api/reviews/{id}/decision`.
7. Decision resumes n8n → patient gets the approved message; escalations page the on-call obstetrician (simulated).
8. Everything is written to the **audit_log** table (who, what, when).

**Chatbot** (`POST /api/chat`, patients only): before any LLM call, the message is scanned for red flags. If found, the LLM is **skipped**, a submission is created and routed to a doctor, and the patient is told to seek care. Otherwise Gemini answers using **only retrieved guideline passages**, with citations, no diagnosis, no doses. Patient text is wrapped in `<patient_message>` tags to reduce **prompt injection**.

---

## 9. Data model (SQLite tables)

`patients`, `submissions` (each check-in), `assessments` (AI + rule result, trace, citations), `reviews` (HITL queue, resume_url, decision), `messages` (patient ↔ AI/doctor), `alerts`, `audit_log`, `users`, `sessions`.

Synthetic patients: P-1002 (chronic hypertension), P-1003 (gestational diabetes), P-1005 (rising BP), P-1009 (routine).

---

## 10. Security & access control (`app/auth.py`, `app/main.py`)

- Passwords hashed with **PBKDF2-SHA256, 200,000 iterations, random 16-byte salt**; constant-time comparison.
- Login creates a random session token; the browser gets it in an **HttpOnly, SameSite=Strict** cookie; the DB stores only its **SHA-256 hash**. Sessions expire after 8 hours.
- **Account lockout:** 5 failed logins → locked 5 minutes.
- **Role-based access control (RBAC)** enforced on the server with a FastAPI dependency `require(*roles)` on every endpoint:
  - **patient:** only their own record, check-ins and chat (any `patient_id` they send is ignored),
  - **nurse:** record vitals for patients, worklist, alerts, read-only review status,
  - **doctor:** review queue and decisions (decision is signed with the logged-in doctor's name),
  - **admin:** users, patient registry, system status, audit log, but **no clinical data**.
- Internal endpoints for n8n are protected by `X-Internal-Token`.
- Frontend escapes all user text (`esc()`) to prevent XSS.

---

## 11. Frontend

- `/login` page with role tabs; `/patient`, `/nurse`, `/doctor`, `/admin` portals share one template (`portal.html`) and one script (`app.js`) that renders role-specific views.
- Design: neutral palette with one accent colour per role, icons on every action (SVG sprite in `icons.js`), subtle animations disabled under `prefers-reduced-motion`, keyboard shortcuts 1–9 to switch pages.
- Talks to the API with `fetch` (cookie auth).

---

## 12. Key concepts I should learn from this project

1. REST APIs with FastAPI; dependency injection; background tasks; HTTP status codes (202, 401, 403, 409, 422)
2. RAG end to end: chunking, overlap, embeddings, vector similarity (cosine), vector databases, metadata and citations, result diversification
3. LLM agents: system prompts, tool/function calling, structured JSON output, retries and rate limits
4. AI safety in healthcare: deterministic safety floor, guardrails before the LLM, human-in-the-loop, prompt injection, never letting AI lower risk
5. Workflow orchestration with n8n: webhooks, HTTP Request nodes, IF/Switch, Wait/resume URLs, schedules, environment variables
6. Resilience: fallbacks, graceful degradation, idempotency (`assess()` returns the existing result if already run)
7. Authentication & authorization: hashing vs encryption, salts, sessions vs JWTs, cookies flags, RBAC, least privilege, audit logs
8. Testing with pytest; synthetic data and why real patient data must not be used (privacy, HIPAA/DPDP-style regulation)
9. How this would need to change for real production (Postgres, managed Qdrant, real SMS, HTTPS, clinical validation, regulatory approval)

Please start with a 5-minute big-picture explanation of the architecture, then go to topic 1.
