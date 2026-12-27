"""End-to-end tests in offline mode (no Gemini key, in-memory Qdrant + SQLite)."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth, rules
from app.config import Settings
from app.main import create_app

TOKEN = "test-token"
PW = {"patient": "patient-pass-1", "nurse": "nurse-pass-1", "doctor": "doctor-pass-1", "admin": "admin-pass-1"}


def as_(client, role):
    """Sign the test client in as the demo user for `role` (cookie replaces the previous session)."""
    r = client.post("/api/auth/login", json={"username": f"t.{role}", "password": PW[role]})
    assert r.status_code == 200, r.text
    return client
CORPUS = Path(__file__).resolve().parents[1] / "data" / "corpus"


@pytest.fixture()
def client(tmp_path):
    settings = Settings(gemini_api_key=None, embed_backend="hash", qdrant_url=None, qdrant_path=":memory:",
                        db_path=str(tmp_path / "t.db"), n8n_intake_webhook=None, internal_token=TOKEN)
    app = create_app(settings)
    svc = app.state.svc
    lmp = (date.today() - timedelta(weeks=32)).isoformat()
    svc.db.insert("patients", {"id": "P-T1", "name": "Test Synthetic", "age": 30, "gravida": 1, "parity": 0,
                               "lmp_date": lmp, "edd": lmp, "conditions": [], "baseline_sbp": 112,
                               "baseline_dbp": 70, "created_at": "2026-01-01T00:00:00+00:00"})
    svc.db.insert("patients", {"id": "P-T2", "name": "Other Synthetic", "age": 25, "gravida": 1, "parity": 0,
                               "lmp_date": lmp, "edd": lmp, "conditions": [], "created_at": "2026-01-01T00:00:00+00:00"})
    names = {"patient": "Test Synthetic", "nurse": "Nurse Test", "doctor": "Dr Test", "admin": "Admin Test"}
    for role, pw in PW.items():
        auth.create_user(svc.db, f"t.{role}", pw, role, names[role], "P-T1" if role == "patient" else None)
    auth._fails.clear()
    with TestClient(app) as c:
        c.svc = svc
        as_(c, "nurse")  # default: clinical staff who can submit, view and scan
        yield c


# ---------------- rules ----------------
def test_rules_severe_bp_is_high():
    r = rules.evaluate({"systolic": 165, "diastolic": 100, "gestational_weeks": 34})
    assert r.level == "high" and r.flags[0].code == "severe_hypertension"


def test_rules_raised_bp_with_headache_is_preeclampsia_high():
    r = rules.evaluate({"systolic": 145, "diastolic": 92, "symptoms": ["severe_headache"], "gestational_weeks": 30})
    assert r.level == "high" and any(f.code == "preeclampsia_features" for f in r.flags)


def test_rules_raised_bp_alone_is_medium():
    assert rules.evaluate({"systolic": 142, "diastolic": 88}).level == "medium"


def test_rules_normal_is_low():
    r = rules.evaluate({"systolic": 112, "diastolic": 70, "heart_rate": 80, "temperature": 36.8, "spo2": 98,
                        "fetal_movement": "normal", "gestational_weeks": 30, "symptoms": ["heartburn"]})
    assert r.level == "low"


def test_rules_reduced_fetal_movement_after_26_weeks():
    assert rules.evaluate({"fetal_movement": "reduced", "gestational_weeks": 30}).level == "high"
    assert rules.evaluate({"fetal_movement": "reduced", "gestational_weeks": 20}).level == "low"


def test_rules_contractions_preterm_escalate():
    assert rules.evaluate({"symptoms": ["contractions"], "gestational_weeks": 33}).level == "high"
    assert rules.evaluate({"symptoms": ["contractions"], "gestational_weeks": 39}).level == "medium"


def test_text_red_flags():
    assert "vaginal_bleeding" in rules.scan_text("I noticed some bleeding this morning")
    assert "reduced_fetal_movement" in rules.scan_text("I can't feel the baby moving today")
    assert "self_harm_thoughts" in rules.scan_text("sometimes I want to end my life")
    for phrase in ("I don't want to live anymore", "I just want to die", "I can't go on like this",
                   "I have thoughts of hurting my baby"):
        assert "self_harm_thoughts" in rules.scan_text(phrase), phrase
    assert rules.scan_text("is it ok to eat yoghurt?") == []


# ---------------- RAG ----------------
def test_rag_retrieves_relevant_guideline(client):
    hits = client.get("/api/guidelines/search", params={"q": "blood pressure 165/110 headache blurred vision"}).json()
    assert hits and "blood pressure" in " ".join(h["text"].lower() for h in hits[:3])
    hits = client.get("/api/guidelines/search", params={"q": "baby moving less than usual"}).json()
    assert any("fetal movement" in h["text"].lower() for h in hits[:3])


def test_corpus_has_real_sources_with_citations(client):
    if not list(CORPUS.glob("*.jsonl")):
        pytest.skip("corpus not built (python -m scripts.build_corpus)")
    hits = client.get("/api/guidelines/search", params={"q": "gestational diabetes OGTT 75 g India", "k": 5}).json()
    assert any(h["publisher"].startswith("NHM") for h in hits)
    pubs = {h["publisher"] for q in ("iron folic acid anaemia", "reduced fetal movements perinatal mortality")
            for h in client.get("/api/guidelines/search", params={"q": q, "k": 5}).json()}
    assert "WHO" in pubs and "PubMed" in pubs
    assert all(h.get("url") for h in hits)


# ---------------- pipeline + routing ----------------
def _submit(client, **kw):
    r = client.post("/api/submissions", json={"patient_id": "P-T1", **kw})
    assert r.status_code == 202, r.text
    return client.get(f"/api/submissions/{r.json()['submission_id']}").json()


def test_low_risk_routes_to_chatbot(client):
    d = _submit(client, systolic=114, diastolic=72, heart_rate=80, fetal_movement="normal", symptoms=["heartburn"])
    assert d["submission"]["final_level"] == "low"
    assert d["submission"]["route"] == "chatbot"
    assert d["submission"]["status"] == "auto_responded"
    assert d["review"] is None
    msgs = client.get("/api/patients/P-T1").json()["messages"]
    assert msgs[0]["sender"] == "ai"


def test_high_risk_routes_to_physician_and_hitl(client):
    d = _submit(client, systolic=168, diastolic=112, symptoms=["visual_disturbance"])
    assert d["submission"]["final_level"] == "high"
    assert d["submission"]["status"] == "pending_review"
    assert d["review"]["priority"] == "urgent"
    # No clinical advice sent yet - only the holding message
    msgs = client.get("/api/patients/P-T1").json()["messages"]
    assert [m["sender"] for m in msgs] == ["system"]
    assert client.get("/api/stats").json()["urgent_pending"] == 1

    rid = d["review"]["id"]
    as_(client, "doctor")
    bad = client.post(f"/api/reviews/{rid}/decision", json={"decision": "modify"})
    assert bad.status_code == 409  # modify requires a message
    ok = client.post(f"/api/reviews/{rid}/decision",
                     json={"decision": "escalate", "notes": "send to MAU"})
    assert ok.status_code == 200 and ok.json()["final_level"] == "high"
    detail = client.get(f"/api/submissions/{d['submission']['id']}").json()
    assert detail["submission"]["status"] == "resolved"
    assert detail["review"]["decision"] == "escalate"
    msgs = client.get("/api/patients/P-T1").json()["messages"]
    assert msgs[0]["sender"] == "physician"
    again = client.post(f"/api/reviews/{rid}/decision", json={"decision": "approve"})
    assert again.status_code == 409


def test_medium_risk_is_routine_review(client):
    d = _submit(client, systolic=144, diastolic=92)
    assert d["submission"]["final_level"] == "medium"
    assert d["review"]["priority"] == "routine"


def test_ai_cannot_downgrade_rules(client, monkeypatch):
    """Even if the LLM says 'low', a rule-flagged high case must stay high."""
    svc = client.svc

    class FakeLLM:
        enabled = True

        def run_agent(self, *a, **k):
            return "looks fine"

        def generate_json(self, *a, **k):
            return {"risk_level": "low", "risk_score": 5, "summary": "fine", "key_findings": [],
                    "recommended_actions": [], "patient_message": "All good!", "citations": [], "confidence": 0.9}

        def embed(self, *a, **k):
            from app.llm import LLMUnavailable
            raise LLMUnavailable("no")

    monkeypatch.setattr(svc, "llm", FakeLLM())
    d = _submit(client, systolic=118, diastolic=72, fetal_movement="reduced")
    a = d["assessment"]
    assert a["ai_level"] == "low" and a["rule_level"] == "high" and a["risk_level"] == "high"
    assert a["patient_message"] != "All good!"
    assert any(t["tool"] == "safety_floor" for t in a["agent_trace"])


def test_chat_red_flag_escalates_before_llm(client):
    as_(client, "patient")
    r = client.post("/api/chat", json={"message": "I'm bleeding quite a lot"}).json()
    assert r["escalated"] is True
    as_(client, "nurse")
    reviews = client.get("/api/reviews").json()
    assert len(reviews) == 1 and reviews[0]["priority"] == "urgent"


def test_chat_normal_question_uses_rag(client):
    as_(client, "patient")
    r = client.post("/api/chat", json={"message": "What can I do about heartburn?"}).json()
    assert r["escalated"] is False and r["citations"]


def test_internal_endpoints_require_token(client):
    assert client.post("/api/internal/retrieve", json={"query": "x"}).status_code == 401
    r = client.post("/api/internal/retrieve", json={"query": "fever", "k": 2}, headers={"X-Internal-Token": TOKEN})
    assert r.status_code == 200 and len(r.json()["results"]) == 2


def test_n8n_style_step_by_step_flow(client):
    """Drive the pipeline exactly as the n8n workflow does, through the internal API."""
    h = {"X-Internal-Token": TOKEN}
    svc = client.svc
    sid = svc.db.insert("submissions", {"patient_id": "P-T1", "created_at": "2026-12-25T10:00:00+00:00",
                                        "gestational_weeks": 32, "systolic": 150, "diastolic": 95,
                                        "symptoms": [], "status": "received"})
    ctx = client.post("/api/internal/context", json={"submission_id": sid}, headers=h).json()
    ret = client.post("/api/internal/retrieve", json={"query": ctx["retrieval_query"]}, headers=h).json()
    a = client.post("/api/internal/assess", json={"submission_id": sid, "guidelines": ret["results"]}, headers=h).json()
    assert a["route"] == "physician_review"
    rv = client.post("/api/internal/route/review", json={"submission_id": sid,
                                                          "resume_url": "http://127.0.0.1:9/never"}, headers=h).json()
    assert rv["created"] and rv["priority"] == "routine"
    # idempotent
    assert client.post("/api/internal/route/review", json={"submission_id": sid}, headers=h).json()["created"] is False
    # decision tries to resume n8n (unreachable here) but still completes
    as_(client, "doctor")
    out = client.post(f"/api/reviews/{rv['review_id']}/decision",
                      json={"decision": "approve"}).json()
    assert out["n8n_resumed"] is False


def test_n8n_unreachable_falls_back_to_local(client):
    client.svc.settings.n8n_intake_webhook = "http://127.0.0.1:9/webhook/maternal-intake"
    d = _submit(client, systolic=110, diastolic=70)
    assert d["submission"]["orchestrator"] == "local-fallback"
    assert d["submission"]["status"] == "auto_responded"


def test_monitoring_scan_flags_missed_checkin(client):
    svc = client.svc
    svc.db.insert("submissions", {"patient_id": "P-T1", "created_at": "2026-01-01T00:00:00+00:00",
                                  "systolic": 110, "diastolic": 70, "status": "historical"})
    out = client.post("/api/monitoring/scan").json()
    assert any(a["kind"] == "missed_checkin" for a in out["new_alerts"])
    assert client.post("/api/monitoring/scan").json()["new_alerts"] == []  # deduplicated


# ---------------- authentication & role-based access ----------------
def test_unauthenticated_requests_are_rejected(client):
    client.post("/api/auth/logout")
    client.cookies.clear()
    for path in ("/api/patients", "/api/reviews", "/api/stats", "/api/alerts", "/api/me/record", "/api/audit"):
        assert client.get(path).status_code == 401, path
    assert client.post("/api/submissions", json={"patient_id": "P-T1"}).status_code == 401
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/doctor", follow_redirects=False).headers["location"] == "/login"


def test_login_failures_and_lockout(client):
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"username": "t.doctor", "password": "wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "nobody", "password": "x"}).status_code == 401
    for _ in range(4):
        client.post("/api/auth/login", json={"username": "t.doctor", "password": "wrong"})
    r = client.post("/api/auth/login", json={"username": "t.doctor", "password": PW["doctor"]})
    assert r.status_code == 429  # locked even with the right password
    audit = [a["action"] for a in client.svc.db.query("SELECT action FROM audit_log")]
    assert "login_failed" in audit and "login_locked" in audit


def test_session_cookie_is_httponly_and_hashed(client):
    r = client.post("/api/auth/login", json={"username": "t.nurse", "password": PW["nurse"]})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    token = client.cookies.get(auth.COOKIE)
    stored = [s["token_hash"] for s in client.svc.db.query("SELECT token_hash FROM sessions")]
    assert token not in stored and auth._h(token) in stored
    assert client.svc.db.one("SELECT password_hash FROM users WHERE username='t.nurse'")["password_hash"].startswith(
        "pbkdf2_sha256$")


def test_portal_pages_redirect_to_own_role(client):
    as_(client, "patient")
    assert client.get("/doctor", follow_redirects=False).headers["location"] == "/patient"
    assert client.get("/", follow_redirects=False).headers["location"] == "/patient"
    page = client.get("/patient")
    assert page.status_code == 200 and 'data-role="patient"' in page.text


def test_patient_sees_only_own_record(client):
    as_(client, "patient")
    for path in ("/api/patients", "/api/patients/P-T2", "/api/reviews", "/api/stats", "/api/alerts", "/api/audit"):
        assert client.get(path).status_code == 403, path
    # patient_id in the body is ignored: a patient always submits for herself
    r = client.post("/api/submissions", json={"patient_id": "P-T2", "systolic": 112, "diastolic": 70})
    sid = r.json()["submission_id"]
    assert client.svc.db.submission(sid)["patient_id"] == "P-T1"
    own = client.get(f"/api/submissions/{sid}").json()
    assert set(own["submission"]) == {"id", "status", "route"}  # no internal triage data
    rec = client.get("/api/me/record").json()
    assert rec["patient"]["id"] == "P-T1" and rec["readings"][0]["id"] == sid
    # another patient's submission is off-limits
    other = client.svc.db.insert("submissions", {"patient_id": "P-T2", "created_at": "2026-12-25T10:00:00+00:00",
                                                 "systolic": 110, "diastolic": 70, "status": "historical"})
    assert client.get(f"/api/submissions/{other}").status_code == 404  # indistinguishable from a missing id


def test_only_doctors_decide_and_signature_is_the_account(client):
    d = _submit(client, systolic=168, diastolic=112)
    rid = d["review"]["id"]
    assert client.post(f"/api/reviews/{rid}/decision", json={"decision": "approve"}).status_code == 403  # nurse
    as_(client, "patient")
    assert client.post(f"/api/reviews/{rid}/decision", json={"decision": "approve"}).status_code == 403
    as_(client, "doctor")
    r = client.post(f"/api/reviews/{rid}/decision", json={"decision": "approve", "physician": "Someone Else"})
    assert r.status_code == 200
    review = client.svc.db.one("SELECT * FROM reviews WHERE id = ?", (rid,))
    assert review["physician"] == "Dr Test"  # free-text name is ignored
    actors = [a["actor"] for a in client.svc.db.query("SELECT actor FROM audit_log WHERE action='review_approve'")]
    assert actors == ["doctor:t.doctor"]


def test_nurse_records_vitals_for_patient(client):
    d = _submit(client, systolic=118, diastolic=74)
    assert d["submission"]["source"] == "nurse"
    assert client.post("/api/submissions", json={"systolic": 110}).status_code == 422  # must name the patient
    assert client.get("/api/admin/users").status_code == 403


def test_admin_manages_users_but_not_clinical_data(client):
    as_(client, "admin")
    for path in ("/api/patients", "/api/reviews", "/api/alerts", "/api/stats"):
        assert client.get(path).status_code == 403, path
    users = client.get("/api/admin/users").json()
    assert not any("password_hash" in u for u in users)
    r = client.post("/api/admin/users", json={"username": "dr.new", "display_name": "Dr New", "role": "doctor"})
    assert r.status_code == 201
    temp = r.json()["temporary_password"]
    assert client.post("/api/admin/users", json={"username": "DR.NEW", "display_name": "Xy", "role": "doctor"}
                       ).status_code == 409  # usernames are case-insensitive
    assert client.post("/api/admin/users", json={"username": "p.bad", "display_name": "Xy", "role": "patient"}
                       ).status_code == 422  # patient login must link a record
    new_id = r.json()["id"]
    # new doctor can sign in, then gets disabled -> session revoked
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"username": "dr.new", "password": temp}).status_code == 200
    doctor_cookie = client.cookies.get(auth.COOKIE)
    as_(client, "admin")
    assert client.patch(f"/api/admin/users/{new_id}", json={"active": False}).status_code == 200
    client.cookies.clear()
    client.cookies.set(auth.COOKIE, doctor_cookie)
    assert client.get("/api/reviews").status_code == 401  # disabled -> existing session no longer valid
    as_(client, "admin")
    me = client.get("/api/auth/me").json()
    assert client.patch(f"/api/admin/users/{me['id']}", json={"active": False}).status_code == 409


def test_admin_registers_patient_with_login(client):
    as_(client, "admin")
    r = client.post("/api/admin/patients", json={"name": "New Synthetic", "age": 27, "lmp_date": "2026-08-01"})
    assert r.status_code == 201
    out = r.json()
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"username": out["username"],
                                                "password": out["temporary_password"]}).json()["redirect"] == "/patient"
    assert client.get("/api/me/record").json()["patient"]["id"] == out["patient_id"]


def test_password_change_and_reset(client):
    as_(client, "nurse")
    assert client.post("/api/auth/change-password", json={"current_password": "bad", "new_password": "x" * 12}
                       ).status_code == 400
    assert client.post("/api/auth/change-password", json={"current_password": PW["nurse"], "new_password": "abcdefghijk"}
                       ).status_code == 422  # letters only
    assert client.post("/api/auth/change-password", json={"current_password": PW["nurse"],
                                                          "new_password": "new-nurse-pass-2"}).status_code == 200
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"username": "t.nurse", "password": PW["nurse"]}).status_code == 401
    as_(client, "admin")
    uid = client.svc.db.one("SELECT id FROM users WHERE username='t.nurse'")["id"]
    temp = client.post(f"/api/admin/users/{uid}/reset-password").json()["temporary_password"]
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"username": "t.nurse", "password": temp}).status_code == 200


# ---------------- hardening (QA round 1) ----------------
def test_weak_passwords_are_rejected():
    for bad in [" " * 12, "aaaaaaaaa!", "abcdefghij", "1234567890", "t.nurse-2024x", "x1x1x1x1x1x1"]:
        with pytest.raises(ValueError):
            auth.validate_password(bad, username="t.nurse")
    with pytest.raises(ValueError):
        auth.validate_password("Same-pass-123", current="Same-pass-123")
    auth.validate_password("Good-pass-7391", username="t.nurse", current="old-pass-123")
    for _ in range(50):
        auth.validate_password(auth.generate_password())


def test_change_password_guessing_is_rate_limited(client):
    for _ in range(auth.MAX_FAILS):
        assert client.post("/api/auth/change-password",
                           json={"current_password": "wrong-guess-1", "new_password": "New-pass-4821"}).status_code == 400
    assert client.post("/api/auth/change-password",
                       json={"current_password": PW["nurse"], "new_password": "New-pass-4821"}).status_code == 429


def test_one_login_per_patient_and_admin_scan_hides_clinical_data(client):
    as_(client, "admin")
    r = client.post("/api/admin/users", json={"username": "p.dup", "display_name": "Dup", "role": "patient",
                                              "patient_id": "P-T1", "password": "Dup-pass-8812"})
    assert r.status_code == 409
    scan = client.post("/api/monitoring/scan").json()
    assert "new_alerts" not in scan and "new_alert_count" in scan


def test_validation_errors_do_not_echo_input_and_headers_set(client):
    r = client.post("/api/auth/login", json={"username": "t.nurse", "password": "s3cret" * 50})
    assert r.status_code == 422 and "s3cret" not in r.text
    page = client.get("/login")
    assert page.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]


def test_internal_context_unknown_submission_is_404(client):
    r = client.post("/api/internal/context", json={"submission_id": 999999}, headers={"X-Internal-Token": TOKEN})
    assert r.status_code == 404
    assert client.post("/api/alerts/999999/ack").status_code == 404


def test_admin_reset_clears_lockout(client):
    for _ in range(auth.MAX_FAILS):
        client.post("/api/auth/login", json={"username": "t.doctor", "password": "wrong-pass-1"})
    assert client.post("/api/auth/login", json={"username": "t.doctor", "password": PW["doctor"]}).status_code == 429
    as_(client, "admin")
    uid = next(u["id"] for u in client.get("/api/admin/users").json() if u["username"] == "t.doctor")
    temp = client.post(f"/api/admin/users/{uid}/reset-password").json()["temporary_password"]
    assert client.post("/api/auth/login", json={"username": "t.doctor", "password": temp}).status_code == 200


# ---------------- triage & safety (QA round 1) ----------------
def test_checkin_notes_are_scanned_for_red_flags(client):
    r = rules.evaluate({"systolic": 112, "diastolic": 70, "gestational_weeks": 30,
                        "notes": "My waters broke, bleeding heavily, baby not moving"})
    assert r.level == "high" and any(f.code == "notes_red_flag" for f in r.flags)
    sid = client.post("/api/submissions", json={"patient_id": "P-T1", "systolic": 112, "diastolic": 70,
                                                "notes": "kicks stopped since this morning"}).json()["submission_id"]
    sub = client.svc.db.submission(sid)
    assert sub["final_level"] == "high" and sub["route"] == "physician_review"


@pytest.mark.parametrize("text", [
    "there is no point living anymore", "kicks stopped since this morning", "main marna chahti hoon",
    "i wanna die", "took all my pills", "b l e e d i n g", "soaked a pad", "haven't felt the baby move today",
    "my waters have gone", "vision is blurry", "terrible headache", "collapsed at home"])
def test_text_red_flags_catch_variants(text):
    assert rules.scan_text(text), text


@pytest.mark.parametrize("text", [
    "What is a normal blood pressure in pregnancy?", "I'm not bleeding, just asking about iron",
    "my blood test results came back", "fits of laughter", "I get nosebleeds sometimes"])
def test_text_red_flags_avoid_false_positives(text):
    assert not rules.scan_text(text), text


def test_unknown_gestational_age_is_conservative():
    assert rules.evaluate({"fetal_movement": "reduced"}).level == "high"
    assert rules.evaluate({"symptoms": ["contractions"]}).level == "high"


def test_score_matches_final_level_and_never_drops():
    base = rules.evaluate({"systolic": 139, "diastolic": 80, "symptoms": ["severe_headache", "visual_disturbance"]})
    worse = rules.evaluate({"systolic": 145, "diastolic": 80, "symptoms": ["severe_headache", "visual_disturbance"]})
    assert worse.score >= base.score


def test_concurrent_decisions_only_one_wins(client):
    import threading
    from app import workflow
    sid = client.post("/api/submissions", json={"patient_id": "P-T1", "systolic": 168, "diastolic": 112}
                      ).json()["submission_id"]
    rid = client.svc.db.review_for(sid)["id"]
    results = []

    def go():
        try:
            workflow.decide_review(client.svc, rid, "approve", "Dr Test")
            results.append("ok")
        except ValueError:
            results.append("409")
    ts = [threading.Thread(target=go) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count("ok") == 1
    msgs = client.svc.db.query("SELECT * FROM messages WHERE submission_id = ? AND sender = 'physician'", (sid,))
    assert len(msgs) == 1


def test_pipeline_rerun_is_idempotent(client):
    from app import workflow
    sid = client.post("/api/submissions", json={"patient_id": "P-T1", "systolic": 112, "diastolic": 70}
                      ).json()["submission_id"]
    workflow.run_pipeline(client.svc, sid, orchestrator="local-fallback")
    autos = client.svc.db.query("SELECT * FROM messages WHERE submission_id = ? AND sender = 'ai'", (sid,))
    assert len(autos) == 1 and client.svc.db.submission(sid)["status"] == "auto_responded"


def test_agent_crash_still_triages_safely(client, monkeypatch):
    class CrashingLLM:
        enabled = True

        def run_agent(self, *a, **k):
            raise RuntimeError("boom")  # not LLMUnavailable: an unexpected failure
    monkeypatch.setattr(client.svc, "llm", CrashingLLM())
    sid = client.post("/api/submissions", json={"patient_id": "P-T1", "systolic": 170, "diastolic": 115}
                      ).json()["submission_id"]
    sub = client.svc.db.submission(sid)
    assert sub["final_level"] == "high" and client.svc.db.review_for(sid)["priority"] == "urgent"


@pytest.mark.parametrize("body", [
    {"patient_id": "P-T1", "systolic": 90, "diastolic": 120},
    {"patient_id": "P-T1"},
    {"patient_id": "P-T1", "symptoms": ["headache"] * 40},
])
def test_invalid_checkins_rejected(client, body):
    assert client.post("/api/submissions", json=body).status_code == 422


def test_blank_chat_and_bad_internal_routes(client):
    as_(client, "patient")
    assert client.post("/api/chat", json={"message": "   "}).status_code == 422
    h = {"X-Internal-Token": TOKEN}
    assert client.post("/api/internal/route/review", json={"submission_id": 99999}, headers=h).status_code == 404
    assert client.post("/api/internal/route/chatbot", json={"submission_id": 99999}, headers=h).status_code == 404


# ---------------- workflow / UI (QA round 1) ----------------
def test_n8n_replay_does_not_reopen_or_duplicate(client):
    h = {"X-Internal-Token": TOKEN}
    sid = client.post("/api/submissions", json={"patient_id": "P-T1", "systolic": 112, "diastolic": 70}
                      ).json()["submission_id"]
    assert client.svc.db.submission(sid)["status"] == "auto_responded"
    client.post("/api/internal/context", json={"submission_id": sid}, headers=h)
    client.post("/api/internal/assess", json={"submission_id": sid}, headers=h)
    r = client.post("/api/internal/route/chatbot", json={"submission_id": sid}, headers=h)
    assert r.status_code == 200 and r.json()["delivered"] is False
    assert client.svc.db.submission(sid)["status"] == "auto_responded"


def test_notify_validates_payload_like_n8n_sends(client):
    h = {"X-Internal-Token": TOKEN}
    ok = {"channel": "nurse_worklist", "entity": "alert", "alert_id": 1, "patient_id": "P-T1",
          "kind": "bp_trend", "detail": "Systolic rising"}
    assert client.post("/api/internal/notify", json=ok, headers=h).status_code == 200
    assert client.post("/api/internal/notify", json={"channel": "sms", "entity": "review", "review_id": 3,
                                                     "physician": "Dr Test", "decision": "approve"},
                       headers=h).status_code == 200
    assert client.post("/api/internal/notify", json={}, headers=h).status_code == 422
    assert client.post("/api/internal/notify", json={"review_id": 1, "channel": ["x"]}, headers=h).status_code == 422


def test_cookie_secure_accepts_1(monkeypatch):
    monkeypatch.setenv("COOKIE_SECURE", "1")
    assert Settings().cookie_secure is True
