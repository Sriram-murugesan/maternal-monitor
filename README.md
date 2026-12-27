<p align="center">
  <img src="docs/karu-logo.png" alt="Karu logo: a pregnant woman looking up at a crescent moon" width="140">
</p>

<h1 align="center">Karu</h1>

<p align="center"><b>Watching over mothers between visits.</b><br>
An AI care companion that spots pregnancy warning signs early and puts a doctor in the loop before anything clinical reaches the mother.</p>

<p align="center">
  <i>Prototype · synthetic data only · not for clinical use</i>
</p>

---

Pre-eclampsia, bleeding and reduced fetal movement often show warning signs days before they become emergencies, but between antenatal visits nobody is watching. **Karu** (கரு, "embryo / womb") closes that gap:

- 🤰 **Mothers check in** in a minute: blood pressure, baby's movements, how they feel.
- 📚 **AI reads it against real guidelines** (WHO, India's NHM, PubMed) and cites every source.
- 🚦 **Low risk** gets a warm, guideline-grounded reply. **Medium/high risk** goes to a **doctor, who decides** before anything is sent.
- 🛡️ **Safety first:** hard clinical rules can never be lowered by the AI, and danger signs typed in chat skip the AI and go straight to a doctor.
- 👩‍⚕️ **Portals for every role** (patient, nurse, doctor, admin) with a full audit trail.

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/02-patient-home.png" alt="Patient home: daily check-in and AI answer with guideline sources"><br><sub><b>Mother:</b> daily check-in and cited answers</sub></td>
    <td width="50%"><img src="docs/screenshots/04-doctor-review.png" alt="Doctor review: red flags, AI assessment, rules vs AI risk"><br><sub><b>Doctor:</b> red flags, AI assessment, one-click decision</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/03-doctor-overview.png" alt="Doctor overview: urgent reviews, alerts and risk across patients"><br><sub><b>Doctor overview:</b> urgent cases first</sub></td>
    <td><img src="docs/screenshots/08-patient-record.png" alt="Patient record: blood pressure trend crossing thresholds"><br><sub><b>Patient record:</b> BP trend against 140/90/160 thresholds</sub></td>
  </tr>
</table>

**🤝 Looking for partners.** Karu is a working prototype. We're looking for **obstetricians, hospitals and maternal-health NGOs in India** to help validate the clinical rules and run a pilot. Open an issue or reach out.

> ⚠️ **Synthetic patient data only, not for clinical use.** All patients, names, phone numbers and readings are made up. The knowledge base comes from real public guidelines (WHO, NHM India) and PubMed abstracts, but the triage thresholds in `rules.py` have not been clinically validated. Karu is not a medical device.

## How it works

Karu is an agentic system: **n8n** orchestrates the workflow, **RAG** retrieves guideline passages from **Qdrant**, a **Gemini** agent assesses each case with tool calls, and **human-in-the-loop** approval pauses the workflow until a physician approves, edits or escalates.

## Architecture

```
 Patient / nurse portal ─► POST /api/submissions ─► n8n "Maternal Intake & Agentic Triage"
                                                 │
                                                 ├─ 1. Load context + deterministic red-flag rules   /api/internal/context
                                                 ├─ 2. RAG retrieval: local bge-small → Qdrant       /api/internal/retrieve
                                                 ├─ 3. Gemini agent (tool calls) → structured JSON    /api/internal/assess
                                                 │      safety floor: final = max(rules, AI)
                                                 ├─ 4. IF route == chatbot ───► AI reply to patient   /api/internal/route/chatbot
                                                 └─ 4'. else ─► create physician review (stores $execution.resumeUrl)
                                                              └─► Wait node (HITL) ◄── physician decides in dashboard
                                                                     └─► notify patient (SMS mock) ─► IF escalated → page on-call

 n8n "Patient Monitoring (Scheduled)" every 6h ─► /api/internal/monitoring/scan ─► page / nurse worklist per alert
```

| Component | Where | Notes |
|---|---|---|
| Orchestration | `n8n/workflows/*.json` | Import into n8n. If n8n is unset or unreachable, the API runs the same steps in-process (`workflow.run_pipeline`). Every step is idempotent: replaying a step never re-opens a finished case or messages the patient twice. |
| Red-flag rules | `backend/app/rules.py` | Deterministic **safety floor**: severe BP, pre-eclampsia features, bleeding, reduced fetal movement ≥26 wks, fever, SpO₂ < 95, preterm contractions, self-harm and more. |
| RAG | `backend/app/rag.py`, `scripts/build_corpus.py` | **~3,070 passages from 7 WHO guidelines, 5 NHM/MoHFW (India) guidelines and 115 PubMed systematic reviews** (see *Knowledge base*). Embeddings are made **locally and for free** with `BAAI/bge-small-en-v1.5` (fastembed), stored in **Qdrant**. A hashed lexical index is kept as a fallback. Set `EMBED_BACKEND=gemini` to use Gemini embeddings instead. Results allow at most 2 passages per document. |
| Agent | `backend/app/agent.py` | Gemini with automatic function calling. Tools: `search_guidelines`, `get_patient_history`, `get_bp_trend`. A second call produces a Pydantic-validated JSON assessment. The full tool trace is stored and shown to the physician. |
| HITL | `workflow.decide_review` | For medium/high cases, the patient gets only a holding message until a physician acts: **approve**, **modify** (edit the draft) or **escalate**. The physician can override the risk level. The decision resumes the waiting n8n execution. |
| Chatbot | `workflow.chat` | Patient messages (and check-in notes) are checked against red-flag patterns **before** any LLM sees them, including misspellings, spaced-out letters and common romanised Hindi phrases. A match opens an urgent review. Other questions get RAG-grounded answers. |
| Monitoring | `workflow.monitoring_scan` | Flags missed check-ins (≥3 days), rising BP trends, overdue reviews (urgent: 30-minute SLA, routine: 24 hours) and due dates within 14 days. |
| Portals | `backend/app/static/` | Sign-in page plus four role portals: **patient** (check-in, messages, chat), **nurse** (worklist, record vitals, alerts), **doctor** (review queue, patients, alerts), **admin** (users, registry, system, audit log). |
| Storage | SQLite (`backend/var/maternal.db`) | Tables: patients, submissions, assessments, reviews, messages, alerts, audit_log, users, sessions. |

## Quick start (local, no Docker)

```bash
cd backend
uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt   # or: python -m venv .venv && pip install -r requirements.txt
cp ../.env.example ../.env          # add GEMINI_API_KEY (optional: it runs in offline-rules mode without one)
.venv/bin/python -m scripts.build_corpus      # one-time: download WHO / NHM / PubMed sources (~10 min)
.venv/bin/python -m scripts.seed --reset     # synthetic patients + live cases through the agent, and demo logins
.venv/bin/uvicorn app.main:create_app --factory --port 8000
```

Or start n8n and the API together with `./start-local.sh` (from the project root).

Open http://localhost:8000/login. Demo usernames and passwords are in `backend/var/demo-credentials.txt`.

- Sign in as a **patient**, use a *Demo fill* preset such as *Severe BP + headache*, then *Send check-in*. Sign in as a **doctor**, open the **Review queue** and choose *Approve & send*, *Send my edit* or *Escalate*.
- In the patient chat, ask "what helps with heartburn?" to get a RAG answer. Try "I'm bleeding" to see the escalation guardrail.

The embedded Qdrant store locks its folder, so stop the API before re-running the seed script. In server mode (`QDRANT_URL`) this doesn't apply.

## Full stack with Docker (n8n + Qdrant + API)

```bash
cp .env.example .env    # set GEMINI_API_KEY and INTERNAL_TOKEN
docker compose up -d --build
docker compose exec api python -m scripts.seed --reset
docker compose exec n8n n8n import:workflow --separate --input=/workflows
```

1. Activate both workflows: `docker compose exec n8n n8n publish:workflow --id=<id>` (IDs from `n8n list:workflow`), or toggle them in the n8n UI at http://localhost:5678 after creating the owner account.
2. The API forwards new check-ins to `http://n8n:5678/webhook/maternal-intake`.
3. Each execution shows in n8n. High-risk executions stay in the *waiting* state until the physician decides in the dashboard at http://localhost:8000.

### Running n8n without Docker (free self-hosted Community Edition, tested with n8n 2.50)

```bash
mkdir -p ~/.local/share/n8n-local && cd ~/.local/share/n8n-local
npm init -y && npm install n8n@2.50.20          # ~2.6 GB, takes a while
export N8N_USER_FOLDER=$PWD/data N8N_DIAGNOSTICS_ENABLED=false
npx n8n import:workflow --separate --input=<repo>/n8n/workflows
npx n8n list:workflow                             # note the two IDs
npx n8n publish:workflow --id=<intake-id>; npx n8n publish:workflow --id=<monitoring-id>

API_BASE=http://localhost:8000 INTERNAL_TOKEN=dev-internal-token N8N_BLOCK_ENV_ACCESS_IN_NODE=false \
N8N_WEBHOOK_URL=http://localhost:5678/ npx n8n start

# in another shell: start the API with n8n orchestration
cd <repo>/backend && N8N_INTAKE_WEBHOOK=http://localhost:5678/webhook/maternal-intake \
  .venv/bin/uvicorn app.main:create_app --factory --port 8000
```

`INTERNAL_TOKEN` must match on both sides (the API's default is `dev-internal-token`). To run the monitoring scan immediately instead of waiting for the 6-hour schedule, use its *Run Scan Now* manual trigger in the editor, or run `npx n8n execute --id=<monitoring-id>` with `N8N_PORT=5679 N8N_RUNNERS_BROKER_PORT=5680` so it doesn't clash with the running server.

To change the workflows, edit `n8n/build_workflows.py` and run `python3 n8n/build_workflows.py`.

## Knowledge base (RAG sources)

Sources are defined in `backend/data/sources.json` and built with:

```bash
cd backend && .venv/bin/python -m scripts.build_corpus     # downloads (cached in data/raw/), extracts, chunks
.venv/bin/python -m scripts.build_corpus --offline         # re-chunk from cached files only
```

| Publisher | Documents |
|---|---|
| **WHO** (via the IRIS repository API) | Antenatal care for a positive pregnancy experience (2016) · Prevention and treatment of pre-eclampsia and eclampsia (2011) · Drug treatment for severe hypertension in pregnancy (2018) · Prevention and treatment of postpartum haemorrhage (2012) · Managing complications in pregnancy and childbirth, 2nd ed. (2017) · Daily iron and folic acid supplementation in pregnant women (2012) · Maternal and newborn care for a positive postnatal experience (2022) |
| **NHM / MoHFW India** | Guidelines for Antenatal Care and Skilled Attendance at Birth by ANMs/LHVs/SNs (2010) · National Guidelines for Diagnosis & Management of Gestational Diabetes Mellitus (2014) · Pradhan Mantri Surakshit Matritva Abhiyan (PMSMA) · CHO Maternal Health booklet (2022) · NHSRC Care During Pregnancy and Childbirth training manual for CHOs (2021) |
| **PubMed** (NCBI E-utilities) | 11 topic queries (pre-eclampsia, BP telemonitoring, GDM, anaemia, fetal movements, haemorrhage, preterm labour, infection, perinatal mental health, India-specific). Each is limited to systematic reviews, meta-analyses and guidelines in English from 2015-2026 with abstracts, and off-topic (non-obstetric) articles are filtered out. **115 articles.** |
| Program protocol | `data/guidelines/10_remote_monitoring_protocol.md`: this demo's own synthetic triage protocol (response times, escalation). |

Each passage stores its publisher, title, year, page (or PMID) and a link, and the dashboard and chatbot cite these. The builder removes tables of contents, bibliographies and reference lists, and splits passages at sentence boundaries. The earlier hand-written summaries are kept, unindexed, in `data/guidelines_legacy/`.

**Why local embeddings?** Gemini's free tier rate-limits embeddings to about 100 texts a minute, with a small daily cap, so indexing ~3,070 passages either takes hours or fails. The local model indexes everything in about 6 minutes on a CPU, with no quota and no cost. Gemini is still used for the agent's reasoning and the chatbot's answers, which need only a few calls per check-in. Generation calls retry automatically when the free tier returns 429.

**Licensing.** Most WHO guidelines are CC BY-NC-SA 3.0 IGO (some older ones are "all rights reserved"; see each PDF). NHM/MoHFW documents are public Government of India publications. PubMed abstracts stay under their publishers' copyright. The downloaded files (`data/raw/`) and extracted passages (`data/corpus/`) are for local retrieval with citation. Don't redistribute them without checking each licence. To use the latest editions, update the URLs and handles in `sources.json`. NHM's site is slow (about 45 s per request), so the builder caches downloads.

## Portals and logins

Each role signs in at **http://localhost:8000/login** and is sent to its own portal. Every API endpoint checks the role on the server; the UI only hides what a role can't use.

| Portal | Role | Can | Cannot |
|---|---|---|---|
| `/patient` | patient | submit own check-ins, chat with the AI assistant, see own readings and messages | see other patients or internal triage data (risk scores, AI reasoning) |
| `/nurse` | nurse | worklist, patients, acknowledge alerts, run monitoring scan, **record vitals for a patient**, view review status | approve/edit/escalate reviews, manage users |
| `/doctor` | doctor | review queue: **approve / edit / escalate** (signed with the doctor's account name), patients, alerts | manage users |
| `/admin` | admin | create/disable users, reset passwords, register patients (+ portal login), system status, audit log | read clinical records (least privilege) |

Create the demo accounts (3 doctors, 2 nurses, 1 admin, one login per patient). Random passwords are written to `backend/var/demo-credentials.txt` (mode 600, git-ignored):

```bash
cd backend && .venv/bin/python -m scripts.create_users            # add missing accounts
cd backend && .venv/bin/python -m scripts.create_users --rotate   # issue new passwords for all demo accounts
```
`scripts.seed --reset` recreates them automatically.

**Security:**
- **Passwords:** PBKDF2-SHA256 hashes with 200k iterations and a per-user salt. Minimum 10 characters, mixing letters with numbers or symbols.
- **Sessions:** random 256-bit token in an `HttpOnly; SameSite=Strict` cookie; only its SHA-256 hash is stored. Sessions expire after 8 h. Set `COOKIE_SECURE=true` behind HTTPS.
- **Lockout:** 5 failed logins lock the account for 5 minutes.
- **Revocation:** disabling a user, resetting their password, or the user changing their own password ends their other sessions.
- **Audit:** logins, failed logins, lockouts and every clinical action are audited as `role:username`.
- **n8n:** still authenticates with `X-Internal-Token` on `/api/internal/*`.

## Safety design

- **The AI can escalate, never de-escalate.** `final = max(rule_level, ai_level)`. If the rules override the AI, the AI's patient message is replaced with the safe template, and a `safety_floor` step is written to the trace.
- **Nothing clinical goes to medium/high patients without a physician.** They get only a holding message with emergency instructions.
- **Chat red flags skip the LLM.** Bleeding, seizure, reduced movement, self-harm and similar phrases trigger an immediate safety reply and an urgent review.
- **Prompt-injection hygiene.** Patient free text is wrapped in tags, and the model is told to treat it as data.
- **Graceful degradation.** If Gemini is down or there's no key, the system uses rule-based assessments and the hashed retriever. If n8n is unreachable, the pipeline runs in-process. Each fallback is logged in the audit log.
- **Audit trail.** Every assessment, routing step, physician decision (with name), notification and fallback is recorded.

## API (selected)

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/submissions` | Patient check-in (202; processed asynchronously) |
| GET | `/api/submissions/{id}` | Status, assessment, review |
| POST | `/api/chat` | Patient chatbot |
| GET | `/api/reviews` · `/api/reviews/{id}` | HITL queue |
| POST | `/api/reviews/{id}/decision` | Doctor only. `{decision: approve\|modify\|escalate, message?, final_level?, notes?}`, signed with the logged-in doctor's name |
| GET | `/api/patients` · `/api/patients/{id}` | Monitoring |
| POST | `/api/monitoring/scan` | Population scan |
| POST | `/api/internal/*` | n8n steps (header `X-Internal-Token`) |

Interactive docs are at http://localhost:8000/docs.

## Tests

```bash
cd backend && .venv/bin/python -m pytest -q
```

The tests cover the rules, RAG retrieval, low and high routing, the HITL decision flow, "AI cannot downgrade", chat escalation, internal-token auth, the n8n step-by-step flow, fallback when n8n is unreachable, and monitoring dedupe.

## Limitations / next steps

- Authentication is built in (password logins, server-side sessions, role-based access for patient, nurse, doctor and admin), but it is demo-grade: no MFA, no SSO, and the login lockout counter lives in memory. Use an identity provider and HTTPS (`COOKIE_SECURE=1`) before any real use.
- Notifications are mocks that write to the audit log. Replace them with real SMS or email nodes in n8n.
- SQLite plus single-process background tasks are fine for a demo. Use Postgres and a queue for scale.
- Guideline content and thresholds need review by obstetric clinicians and local protocols.
