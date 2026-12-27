# Karu (Maternal AI Monitor) - Claude context

Agentic maternal-healthcare monitoring demo: patients submit vitals/symptoms → rules engine + RAG (WHO / NHM / PubMed guidelines) + Gemini agent assess risk → n8n orchestrates routing → low risk goes to an AI chatbot reply, medium/high goes to physician review (human-in-the-loop). **Synthetic patient data only.**

Deeper walkthrough: `LEARNING_CONTEXT.md`. Run/usage: `README.md`. Manual QA: `MANUAL_TEST_PLAN.md`.

## Stack
- **API**: FastAPI (`backend/app/main.py`, factory `app.main:create_app`), uvicorn on :8000, serves the static UI from `backend/app/static/` (`app.js`, `styles.css`).
- **DB**: SQLite `backend/var/maternal.db` (gitignored).
- **Vector DB**: embedded Qdrant at `backend/var/qdrant`; collection `guidelines_local-bge-small-en-v1-5` (3074 passages) via fastembed BAAI/bge-small-en-v1.5; `guidelines_hash_512` fallback.
- **LLM**: google-genai, `gemini-2.5-flash`. Two calls: agent with automatic function calling (`AGENT_SYSTEM`), then JSON-schema structuring (`STRUCTURE_SYSTEM`). Chat uses `CHAT_SYSTEM`. Prompts live in `backend/app/agent.py` and `backend/app/workflow.py`.
- **Orchestration**: n8n Community Edition (free, self-hosted) 2.x, installed under `~/.local/share/n8n-local`, :5678. Workflows in `n8n/`. HITL uses the Wait node `resumeUrl`. If n8n is unreachable the API runs the pipeline locally.
- **Start everything**: `./start-local.sh` (n8n + API). Login at `http://localhost:8000/login`.

## Core logic (do not weaken)
- `backend/app/rules.py`: deterministic triage + red-flag text guardrail (runs before the LLM; includes self-harm, bleeding, seizure, reduced fetal movement, etc., with negation handling; `NEVER_NEGATE` codes cannot be negated).
- **Safety floor**: final level = max(rules, AI). Score floored by level (medium ≥34, high ≥67).
- Routing: low → chatbot; medium/high → `physician_review`.
- `agent.py`: citations are filtered to passages actually retrieved (`_verified_citations`); any agent exception falls back to the offline assessment.
- `workflow.py`: `decide_review` claims reviews atomically (`UPDATE … WHERE status='pending'`), so concurrent decisions give one 200 + 409s.

## Auth / security
- Portals: patient, nurse, doctor, admin. RBAC via `require(*roles)` (`clinician` = nurse|doctor, `staff` = nurse|doctor|admin).
- PBKDF2-SHA256 (200k), session cookie `mam_session` (HttpOnly, SameSite=Strict, 8h), lockout 5 fails / 5 min, constant-time login.
- n8n → API calls use `X-Internal-Token` (compared with `hmac.compare_digest`).
- Security headers + CSP middleware; 422 errors never echo input.

## Hard rules for Claude
- **Never print or expose** `.env` values (Gemini key, `INTERNAL_TOKEN`) or `backend/var/demo-credentials.txt` (demo passwords, mode 600). The user pastes keys into `.env` themselves.
- **Free services only.**
- **Synthetic data only**; keep the demo at 4 patients.
- **Push to GitHub only with explicit user approval.** Remote: `github.com/Sriram-murugesan/maternal-monitor`, branch `main`.
- Stop only processes Claude started.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Testing
- `cd backend && .venv/bin/python -m pytest -q` → 65 tests should pass.
- Rotate demo passwords: `cd backend && .venv/bin/python -m scripts.create_users --rotate`.

## History
- `d49e204` initial system; `e801049` fixed 44 bugs from a 4-agent QA pass (auth matrix, prompt injection, consistency, UI/a11y, triage fuzzing).

## Known open items (need the user's decision)
- Admin password reset hands the admin a usable credential.
- CSP still allows `'unsafe-inline'` scripts (inline `onclick` handlers).
- Clinical thresholds need clinician review; deliberate false positives remain (e.g. third-party mention of bleeding).
- `scripts.seed --reset` still creates 24 patients.
- No idempotency key on `POST /api/submissions`.
- UI not re-screenshotted after the last CSS changes.

## graphify (knowledge graph of this project + this context)
- Graph lives in `graphify-out/` (gitignored): `graph.json`, `GRAPH_REPORT.md`, `graph.html`. It covers all code plus `CLAUDE.md`, `LEARNING_CONTEXT.md`, `README.md`, `MANUAL_TEST_PLAN.md`.
- Before answering architecture / "where is X" / "what calls Y" questions, consult the graph first: `graphify query "<question>"`, `graphify def NAME`, `graphify callers NAME`, `graphify explain "Node"`.
- After changing code or these docs, refresh with `/graphify . --update`.
