"""FastAPI application: dashboard API, patient portal API, and internal endpoints for n8n."""
from __future__ import annotations

import hmac
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator

from . import agent, auth, rules, workflow
from .config import Settings
from .db import Database, now_iso
from .llm import GeminiLLM
from .rag import GuidelineStore

log = logging.getLogger(__name__)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC = Path(__file__).parent / "static"


class Services:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.db = Database(settings.db_path)
        with self.db.lock:
            self.db.conn.executescript(auth.AUTH_SCHEMA)
            self.db.conn.commit()
        self.llm = GeminiLLM(settings)
        self.rag = GuidelineStore(settings, self.llm)


# ---- request models ------------------------------------------------------
class SubmissionIn(BaseModel):
    patient_id: str | None = None   # ignored for patients (always their own record); required for nurses
    systolic: int | None = Field(None, ge=50, le=260)
    diastolic: int | None = Field(None, ge=30, le=180)
    heart_rate: int | None = Field(None, ge=30, le=220)
    temperature: float | None = Field(None, ge=34, le=43)
    spo2: int | None = Field(None, ge=50, le=100)
    glucose: int | None = Field(None, ge=20, le=600)
    weight_kg: float | None = Field(None, ge=30, le=250)
    fetal_movement: Literal["normal", "reduced", "absent", "not_yet_felt"] | None = None
    symptoms: list[str] = Field([], max_length=30)
    notes: str | None = Field(None, max_length=2000)

    @field_validator("symptoms")
    @classmethod
    def _dedupe(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(v))

    @model_validator(mode="after")
    def _sane(self):
        if self.systolic is not None and self.diastolic is not None and self.diastolic >= self.systolic:
            raise ValueError("diastolic must be lower than systolic")
        vitals = (self.systolic, self.diastolic, self.heart_rate, self.temperature, self.spo2, self.glucose,
                  self.weight_kg, self.fetal_movement)
        if all(v is None for v in vitals) and not self.symptoms and not (self.notes or "").strip():
            raise ValueError("a check-in needs at least one reading, symptom or note")
        return self


class DecisionIn(BaseModel):
    decision: Literal["approve", "modify", "escalate"]
    notes: str = ""
    message: str | None = Field(None, max_length=3000)
    final_level: Literal["low", "medium", "high"] | None = None


class ChatIn(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)

    @field_validator("message")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("message is empty")
        return v.strip()


class LoginIn(BaseModel):
    username: str = Field(..., min_length=1, max_length=80)
    password: str = Field(..., min_length=1, max_length=200)


class PasswordChangeIn(BaseModel):
    current_password: str
    new_password: str = Field(..., min_length=10, max_length=200)


class UserIn(BaseModel):
    username: str = Field(..., min_length=3, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    display_name: str = Field(..., min_length=2, max_length=80)
    role: Literal["patient", "nurse", "doctor", "admin"]
    patient_id: str | None = None
    password: str | None = Field(None, min_length=10, max_length=200)


class UserPatch(BaseModel):
    display_name: str | None = Field(None, min_length=2, max_length=80)
    active: bool | None = None


class PatientIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    age: int = Field(..., ge=12, le=60)
    lmp_date: date
    gravida: int = Field(1, ge=1, le=20)
    parity: int = Field(0, ge=0, le=20)
    conditions: list[str] = []
    baseline_sbp: int | None = Field(None, ge=70, le=200)
    baseline_dbp: int | None = Field(None, ge=40, le=130)
    phone: str | None = Field(None, max_length=30)
    assigned_physician: str | None = Field(None, max_length=80)
    create_login: bool = True

    @model_validator(mode="after")
    def _sane(self):
        weeks = (date.today() - self.lmp_date).days / 7
        if not 0 <= weeks <= 42:
            raise ValueError("lmp_date must be within the last 42 weeks (an ongoing pregnancy)")
        if self.baseline_sbp and self.baseline_dbp and self.baseline_dbp >= self.baseline_sbp:
            raise ValueError("baseline diastolic must be lower than baseline systolic")
        return self
    username: str | None = Field(None, min_length=3, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")


class NotifyIn(BaseModel):
    channel: Literal["sms", "email", "pager", "push", "nurse_worklist"] = "sms"
    entity: Literal["review", "alert", "submission"] = "review"
    review_id: int | None = None
    alert_id: int | None = None
    submission_id: int | None = None
    patient_id: str | None = Field(None, max_length=20)
    decision: str | None = Field(None, max_length=20)
    final_level: str | None = Field(None, max_length=10)
    kind: str | None = Field(None, max_length=40)
    severity: str | None = Field(None, max_length=10)
    message: str | None = Field(None, max_length=1000)
    to: str | None = Field(None, max_length=80)
    physician: str | None = Field(None, max_length=80)
    detail: str | None = Field(None, max_length=500)

    @model_validator(mode="after")
    def _target(self):
        if not (self.review_id or self.alert_id or self.submission_id):
            raise ValueError("one of review_id, alert_id or submission_id is required")
        return self


class SubmissionRef(BaseModel):
    submission_id: int


class RetrieveIn(BaseModel):
    query: str
    k: int = Field(5, ge=1, le=10)


class AssessIn(BaseModel):
    submission_id: int
    guidelines: list[dict] | None = None


class ReviewIn(BaseModel):
    submission_id: int
    resume_url: str | None = None


def gestational_weeks(lmp: str | None, on: date | None = None) -> float | None:
    if not lmp:
        return None
    weeks = round(((on or date.today()) - date.fromisoformat(lmp)).days / 7, 1)
    return weeks if 0 <= weeks <= 45 else None  # impossible values count as unknown (rules then act conservatively)


# ---- app factory ---------------------------------------------------------
def create_app(settings: Settings | None = None) -> FastAPI:
    svc = Services(settings or Settings())
    svc.rag.ensure_ingested()
    app = FastAPI(title="Karu - Maternal AI Monitor", version="1.0",
                  description="Agentic maternal-health monitoring demo (synthetic data only).")
    app.state.svc = svc
    if (svc.settings.internal_token or "") in ("", "dev-internal-token", "change-me") \
            or len(svc.settings.internal_token) < 16:
        log.warning("INTERNAL_TOKEN is a default or short value - set a long random one in .env")

    CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
           "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; "
           "form-action 'self'; frame-ancestors 'none'")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if not request.url.path.startswith(("/docs", "/redoc")):
            response.headers.setdefault("Content-Security-Policy", CSP)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Same shape as FastAPI's default, minus the echoed input (it can contain passwords).
        detail = [{k: v for k, v in e.items() if k in ("type", "loc", "msg")} for e in exc.errors()]
        return JSONResponse({"detail": detail}, status_code=422)

    def internal(x_internal_token: str = Header("")):
        if not hmac.compare_digest(x_internal_token.encode(), (svc.settings.internal_token or "").encode()):
            raise HTTPException(401, "invalid internal token")

    def current_user(request: Request) -> dict:
        user = auth.user_from_request(svc.db, request)
        if not user:
            raise HTTPException(401, "not signed in")
        return user

    def require(*roles: str):
        def dep(user: dict = Depends(current_user)) -> dict:
            if user["role"] not in roles:
                raise HTTPException(403, f"requires role: {', '.join(roles)}")
            return user
        return dep

    clinician = require("nurse", "doctor")
    staff = require("nurse", "doctor", "admin")

    # ---------------- pages ----------------
    PORTALS = {"patient": "Patient portal", "doctor": "Doctor portal", "nurse": "Nurse portal",
               "admin": "Admin console"}

    @app.get("/", include_in_schema=False)
    def index(request: Request):
        user = auth.user_from_request(svc.db, request)
        return RedirectResponse(f"/{user['role']}" if user else "/login", status_code=303)

    @app.get("/login", include_in_schema=False)
    def login_page():
        return FileResponse(STATIC / "login.html")

    def portal_page(role: str):
        def page(request: Request):
            user = auth.user_from_request(svc.db, request)
            if not user:
                return RedirectResponse("/login", status_code=303)
            if user["role"] != role:
                return RedirectResponse(f"/{user['role']}", status_code=303)
            html = (STATIC / "portal.html").read_text(encoding="utf-8")
            return HTMLResponse(html.replace("{{ROLE}}", role).replace("{{TITLE}}", PORTALS[role]))
        return page

    for _role in PORTALS:
        app.add_api_route(f"/{_role}", portal_page(_role), methods=["GET"], include_in_schema=False)

    # ---------------- auth API ----------------
    @app.post("/api/auth/login")
    def do_login(body: LoginIn, response: Response):
        token, user = auth.login(svc.db, body.username, body.password)
        response.set_cookie(auth.COOKIE, token, httponly=True, samesite="strict", secure=svc.settings.cookie_secure,
                            max_age=auth.SESSION_HOURS * 3600, path="/")
        return {"user": auth.public_user(user), "redirect": f"/{user['role']}"}

    @app.post("/api/auth/logout")
    def do_logout(request: Request, response: Response):
        auth.logout(svc.db, request.cookies.get(auth.COOKIE))
        response.delete_cookie(auth.COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/auth/me")
    def me(user: dict = Depends(current_user)):
        return auth.public_user(user)

    @app.post("/api/auth/change-password")
    def change_password(body: PasswordChangeIn, request: Request, user: dict = Depends(current_user)):
        auth.check_not_locked(svc.db, user["username"])
        if not auth.verify_password(body.current_password, user["password_hash"]):
            auth._record_fail(user["username"])
            raise HTTPException(400, "current password is incorrect")
        try:
            auth.validate_password(body.new_password, username=user["username"], current=body.current_password)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        svc.db.update("users", user["id"], {"password_hash": auth.hash_password(body.new_password)})
        # end every other session of this user
        svc.db.conn.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                            (user["id"], auth._h(request.cookies.get(auth.COOKIE, ""))))
        svc.db.conn.commit()
        svc.db.audit(auth.actor(user), "password_changed", "user", user["id"])
        return {"ok": True}

    @app.get("/api/health")
    def health():
        return {"ok": True, "llm": svc.llm.enabled, "model": svc.settings.gemini_model if svc.llm.enabled else None,
                "orchestrator": "n8n" if svc.settings.n8n_intake_webhook else "local",
                "vector_index": svc.rag.stats()}

    @app.get("/api/meta")
    def meta(user: dict = Depends(current_user)):
        return {"symptoms": [{"code": c, "label": v[0]} for c, v in rules.SYMPTOMS.items()], **health()}

    @app.get("/api/stats")
    def stats(user: dict = Depends(clinician)):
        db = svc.db
        latest = db.query("""
            SELECT s.final_level AS level, COUNT(*) AS n FROM submissions s
            JOIN (SELECT patient_id, MAX(id) AS id FROM submissions WHERE final_level IS NOT NULL
                  GROUP BY patient_id) m ON m.id = s.id GROUP BY s.final_level""")
        return {
            "patients": db.one("SELECT COUNT(*) AS n FROM patients WHERE status='active'")["n"],
            "risk_distribution": {r["level"]: r["n"] for r in latest},
            "pending_reviews": db.one("SELECT COUNT(*) AS n FROM reviews WHERE status='pending'")["n"],
            "urgent_pending": db.one(
                "SELECT COUNT(*) AS n FROM reviews WHERE status='pending' AND priority='urgent'")["n"],
            "open_alerts": db.one("SELECT COUNT(*) AS n FROM alerts WHERE acknowledged=0")["n"],
            "submissions_24h": db.one(
                "SELECT COUNT(*) AS n FROM submissions WHERE created_at >= datetime('now','-1 day') "
                "AND source != 'seed'")["n"],
            "auto_responded": db.one("SELECT COUNT(*) AS n FROM submissions WHERE status='auto_responded'")["n"],
            "ai_vs_physician": db.query("""
                SELECT a.ai_level, r.final_level, r.decision, COUNT(*) AS n FROM reviews r
                JOIN assessments a ON a.submission_id = r.submission_id WHERE r.status='decided'
                GROUP BY 1, 2, 3"""),
        }

    # ---------------- patients ----------------
    @app.get("/api/patients")
    def patients(level: str | None = None, q: str | None = None, user: dict = Depends(clinician)):
        rows = svc.db.query("""
            SELECT p.*, s.id AS last_submission_id, s.created_at AS last_checkin, s.final_level AS last_level,
                   s.systolic AS last_sbp, s.diastolic AS last_dbp, s.status AS last_status,
                   (SELECT COUNT(*) FROM reviews r WHERE r.patient_id = p.id AND r.status='pending') AS pending_reviews,
                   (SELECT COUNT(*) FROM alerts al WHERE al.patient_id = p.id AND al.acknowledged=0) AS open_alerts
            FROM patients p
            LEFT JOIN submissions s ON s.id = (SELECT id FROM submissions WHERE patient_id = p.id
                                               ORDER BY created_at DESC, id DESC LIMIT 1)
            ORDER BY CASE s.final_level WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, p.id""")
        for r in rows:
            r["gestational_weeks"] = gestational_weeks(r.get("lmp_date"))
        if level:
            rows = [r for r in rows if r.get("last_level") == level]
        if q:
            ql = q.lower()
            rows = [r for r in rows if ql in r["id"].lower() or ql in r["name"].lower()]
        return rows

    @app.get("/api/patients/{patient_id}")
    def patient_detail(patient_id: str, user: dict = Depends(clinician)):
        p = svc.db.patient(patient_id)
        if not p:
            raise HTTPException(404, "patient not found")
        p["gestational_weeks"] = gestational_weeks(p.get("lmp_date"))
        subs = svc.db.query("""
            SELECT s.*, a.summary, a.engine, a.risk_score FROM submissions s
            LEFT JOIN assessments a ON a.submission_id = s.id
            WHERE s.patient_id = ? ORDER BY s.created_at DESC, s.id DESC LIMIT 60""", (patient_id,))
        return {
            "patient": p, "submissions": subs,
            "messages": svc.db.query("SELECT * FROM messages WHERE patient_id = ? ORDER BY id DESC LIMIT 50",
                                     (patient_id,)),
            "alerts": svc.db.query("SELECT * FROM alerts WHERE patient_id = ? ORDER BY id DESC LIMIT 20",
                                   (patient_id,)),
            "reviews": svc.db.query("SELECT * FROM reviews WHERE patient_id = ? ORDER BY id DESC", (patient_id,)),
        }

    # ---------------- patient portal ----------------
    @app.get("/api/me/record")
    def my_record(user: dict = Depends(require("patient"))):
        """A patient's own view: profile basics, readings and messages - no internal triage data."""
        p = svc.db.patient(user["patient_id"])
        if not p:
            raise HTTPException(404, "patient record not found")
        readings = svc.db.query("""
            SELECT id, created_at, gestational_weeks, systolic, diastolic, heart_rate, temperature, spo2, glucose,
                   weight_kg, fetal_movement, symptoms, notes, status, source
            FROM submissions WHERE patient_id = ? ORDER BY created_at DESC, id DESC LIMIT 60""", (p["id"],))
        return {
            "patient": {"id": p["id"], "name": p["name"], "edd": p["edd"],
                        "gestational_weeks": gestational_weeks(p.get("lmp_date")),
                        "assigned_physician": p.get("assigned_physician")},
            "readings": readings,
            "messages": svc.db.query("SELECT id, created_at, sender, body, meta FROM messages WHERE patient_id = ? "
                                     "ORDER BY id DESC LIMIT 60", (p["id"],)),
        }

    @app.post("/api/submissions", status_code=202)
    def submit(body: SubmissionIn, background: BackgroundTasks,
               user: dict = Depends(require("patient", "nurse"))):
        patient_id = user["patient_id"] if user["role"] == "patient" else body.patient_id
        if not patient_id:
            raise HTTPException(422, "patient_id is required")
        p = svc.db.patient(patient_id)
        if not p:
            raise HTTPException(404, "patient not found")
        if (p.get("status") or "active") != "active":
            raise HTTPException(409, "patient is not active in the monitoring program")
        unknown = [s for s in body.symptoms if s not in rules.SYMPTOMS]
        if unknown:
            raise HTTPException(422, f"unknown symptom codes: {unknown}")
        sub_id = svc.db.insert("submissions", {
            **body.model_dump(), "patient_id": patient_id, "created_at": now_iso(),
            "gestational_weeks": gestational_weeks(p["lmp_date"]),
            "source": "portal" if user["role"] == "patient" else "nurse", "status": "received"})
        svc.db.audit(auth.actor(user), "submitted", "submission", sub_id, {"patient_id": patient_id})
        background.add_task(_safe_orchestrate, svc, sub_id)
        return {"submission_id": sub_id, "status": "received"}

    def _submission_full(submission_id: int) -> dict:
        s = svc.db.submission(submission_id)
        if not s:
            raise HTTPException(404, "submission not found")
        return {"submission": s, "assessment": svc.db.assessment_for(submission_id),
                "review": svc.db.review_for(submission_id), "patient": svc.db.patient(s["patient_id"])}

    @app.get("/api/submissions/{submission_id}")
    def submission_detail(submission_id: int, user: dict = Depends(require("patient", "nurse", "doctor"))):
        s = svc.db.submission(submission_id)
        if not s:
            raise HTTPException(404, "submission not found")
        if user["role"] == "patient" and s["patient_id"] != user["patient_id"]:
            raise HTTPException(404, "submission not found")  # same answer as a missing id: no enumeration
        auth.ensure_patient_access(user, s["patient_id"])
        if user["role"] == "patient":  # patients see processing status only, not the internal assessment
            return {"submission": {"id": s["id"], "status": s["status"], "route": s["route"]}}
        return _submission_full(submission_id)

    @app.post("/api/chat")
    def chat(body: ChatIn, user: dict = Depends(require("patient"))):
        try:
            return workflow.chat(svc, user["patient_id"], body.message)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc

    # ---------------- physician review (HITL) ----------------
    @app.get("/api/reviews")
    def reviews(status: str = Query("pending"), user: dict = Depends(clinician)):
        return svc.db.query("""
            SELECT r.*, p.name, s.final_level AS current_level, s.systolic, s.diastolic, s.symptoms, s.gestational_weeks,
                   a.summary, a.ai_level, a.rule_level, a.risk_score, a.engine
            FROM reviews r JOIN patients p ON p.id = r.patient_id
            JOIN submissions s ON s.id = r.submission_id
            LEFT JOIN assessments a ON a.submission_id = r.submission_id
            WHERE (? = 'all' OR r.status = ?)
            ORDER BY CASE r.priority WHEN 'urgent' THEN 0 ELSE 1 END, r.created_at""", (status, status))

    @app.get("/api/reviews/{review_id}")
    def review_detail(review_id: int, user: dict = Depends(clinician)):
        r = svc.db.one("SELECT * FROM reviews WHERE id = ?", (review_id,))
        if not r:
            raise HTTPException(404, "review not found")
        return {"review": r, **_submission_full(r["submission_id"]),
                "history": svc.db.history(r["patient_id"], limit=10, before_id=r["submission_id"])}

    @app.post("/api/reviews/{review_id}/decision")
    def decide(review_id: int, body: DecisionIn, user: dict = Depends(require("doctor"))):
        try:  # the signing physician is always the logged-in doctor, never free text
            return workflow.decide_review(svc, review_id, body.decision, user["display_name"], body.notes,
                                          body.message, body.final_level, actor=auth.actor(user))
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    # ---------------- alerts / monitoring / audit ----------------
    @app.get("/api/alerts")
    def alerts(open_only: bool = True, user: dict = Depends(clinician)):
        return svc.db.query(f"""SELECT al.*, p.name FROM alerts al JOIN patients p ON p.id = al.patient_id
            {'WHERE al.acknowledged = 0' if open_only else ''}
            ORDER BY CASE al.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, al.id DESC LIMIT 200""")

    @app.post("/api/alerts/{alert_id}/ack")
    def ack(alert_id: int, user: dict = Depends(clinician)):
        row = svc.db.one("SELECT id, acknowledged FROM alerts WHERE id = ?", (alert_id,))
        if not row:
            raise HTTPException(404, "alert not found")
        if row["acknowledged"]:
            return {"ok": True, "already": True}
        svc.db.update("alerts", alert_id, {"acknowledged": 1})
        svc.db.audit(auth.actor(user), "alert_ack", "alert", alert_id)
        return {"ok": True}

    @app.post("/api/monitoring/scan")
    def scan(user: dict = Depends(staff)):
        result = workflow.monitoring_scan(svc)
        if user["role"] == "admin":  # admins see that the scan ran, not the clinical details
            return {"scanned_at": result["scanned_at"], "new_alert_count": len(result["new_alerts"])}
        return result

    @app.get("/api/audit")
    def audit(limit: int = 100, user: dict = Depends(require("admin"))):
        return svc.db.query("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (min(limit, 500),))

    @app.get("/api/guidelines/search")
    def guideline_search(q: str, k: int = 5, user: dict = Depends(staff)):
        return svc.rag.search(q, k=min(k, 10))

    # ---------------- admin console ----------------
    admin = require("admin")

    @app.get("/api/admin/users")
    def list_users(user: dict = Depends(admin)):
        return [auth.public_user(u) for u in svc.db.query("SELECT * FROM users ORDER BY role, username")]

    @app.post("/api/admin/users", status_code=201)
    def add_user(body: UserIn, user: dict = Depends(admin)):
        password = body.password or auth.generate_password()
        try:
            uid = auth.create_user(svc.db, body.username, password, body.role, body.display_name, body.patient_id)
        except ValueError as exc:
            msg = str(exc)
            raise HTTPException(409 if "already" in msg else 422, msg) from exc
        svc.db.audit(auth.actor(user), "user_created", "user", uid, {"username": body.username, "role": body.role})
        return {"id": uid, "username": body.username, "role": body.role,
                "temporary_password": None if body.password else password}

    @app.patch("/api/admin/users/{user_id}")
    def edit_user(user_id: int, body: UserPatch, user: dict = Depends(admin)):
        target = svc.db.one("SELECT * FROM users WHERE id = ?", (user_id,))
        if not target:
            raise HTTPException(404, "user not found")
        if user_id == user["id"] and body.active is False:
            raise HTTPException(409, "you cannot deactivate your own account")
        changes = {k: (int(v) if isinstance(v, bool) else v) for k, v in body.model_dump().items() if v is not None}
        if changes:
            svc.db.update("users", user_id, changes)
            if body.active is True:
                auth.clear_fails(target["username"])
            if body.active is False:
                svc.db.conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
                svc.db.conn.commit()
            svc.db.audit(auth.actor(user), "user_updated", "user", user_id, changes)
        return auth.public_user(svc.db.one("SELECT * FROM users WHERE id = ?", (user_id,)))

    @app.post("/api/admin/users/{user_id}/reset-password")
    def reset_password(user_id: int, user: dict = Depends(admin)):
        if not svc.db.one("SELECT id FROM users WHERE id = ?", (user_id,)):
            raise HTTPException(404, "user not found")
        password = auth.generate_password()
        target = svc.db.one("SELECT username FROM users WHERE id = ?", (user_id,))
        svc.db.update("users", user_id, {"password_hash": auth.hash_password(password)})
        auth.clear_fails(target["username"])
        svc.db.conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        svc.db.conn.commit()
        svc.db.audit(auth.actor(user), "password_reset", "user", user_id)
        return {"temporary_password": password}

    @app.get("/api/admin/patients")
    def admin_patients(user: dict = Depends(admin)):
        """Registry view only (no clinical data): who is enrolled and whether they have a login."""
        return svc.db.query("""SELECT p.id, p.name, p.edd, p.assigned_physician, p.status, p.created_at,
                                      (SELECT username FROM users u WHERE u.patient_id = p.id LIMIT 1) AS username
                               FROM patients p ORDER BY p.id""")

    @app.post("/api/admin/patients", status_code=201)
    def register_patient(body: PatientIn, user: dict = Depends(admin)):
        nums = [int(r["id"][2:]) for r in svc.db.query("SELECT id FROM patients")
                if r["id"].startswith("P-") and r["id"][2:].isdigit()]
        pid = f"P-{max(nums, default=1000) + 1}"
        edd = (body.lmp_date + timedelta(days=280)).isoformat()
        svc.db.insert("patients", {
            "id": pid, "name": body.name, "age": body.age, "gravida": body.gravida, "parity": body.parity,
            "lmp_date": body.lmp_date.isoformat(), "edd": edd, "conditions": body.conditions,
            "baseline_sbp": body.baseline_sbp, "baseline_dbp": body.baseline_dbp, "phone": body.phone,
            "assigned_physician": body.assigned_physician, "status": "active", "synthetic": 1, "created_at": now_iso()})
        out = {"patient_id": pid, "edd": edd, "username": None, "temporary_password": None}
        if body.create_login:
            username = body.username or pid.lower().replace("-", "")
            password = auth.generate_password()
            try:
                auth.create_user(svc.db, username, password, "patient", body.name, pid)
            except ValueError as exc:
                raise HTTPException(409, f"patient {pid} created, but login failed: {exc}") from exc
            out.update(username=username, temporary_password=password)
        svc.db.audit(auth.actor(user), "patient_registered", "patient", pid, {"login": body.create_login})
        return out

    @app.get("/api/admin/system")
    def system_status(user: dict = Depends(admin)):
        n8n_ok = None
        if svc.settings.n8n_intake_webhook:
            import httpx
            base = svc.settings.n8n_intake_webhook.split("/webhook")[0]
            try:
                n8n_ok = httpx.get(f"{base}/healthz", timeout=3).status_code == 200
            except httpx.HTTPError:
                n8n_ok = False
        roles = {r["role"]: r["n"] for r in svc.db.query("SELECT role, COUNT(*) AS n FROM users WHERE active=1 GROUP BY role")}
        return {**health(), "n8n_reachable": n8n_ok, "users_by_role": roles,
                "patients": svc.db.one("SELECT COUNT(*) AS n FROM patients")["n"],
                "submissions": svc.db.one("SELECT COUNT(*) AS n FROM submissions")["n"],
                "active_sessions": svc.db.one("SELECT COUNT(*) AS n FROM sessions WHERE expires_at > ?",
                                              (now_iso(),))["n"],
                "embed_backend": svc.settings.embed_backend}

    # ---------------- internal: called by n8n ----------------
    @app.post("/api/internal/context", dependencies=[Depends(internal)])
    def i_context(body: SubmissionRef):
        sub = svc.db.submission(body.submission_id)
        if not sub:
            raise HTTPException(404, "submission not found")
        if sub["status"] in ("received", "processing", "error"):  # replays must not reopen finished cases
            svc.db.update("submissions", body.submission_id, {"status": "processing", "orchestrator": "n8n"})
        ctx = agent.build_context(svc, body.submission_id)
        return {"submission_id": body.submission_id, "patient_id": ctx["patient"]["id"],
                "rule_level": ctx["rule"]["level"], "flags": ctx["rule"]["flags"],
                "retrieval_query": ctx["retrieval_query"]}

    @app.post("/api/internal/retrieve", dependencies=[Depends(internal)])
    def i_retrieve(body: RetrieveIn):
        return {"query": body.query, "results": svc.rag.search(body.query, k=body.k)}

    @app.post("/api/internal/assess", dependencies=[Depends(internal)])
    def i_assess(body: AssessIn):
        if not svc.db.submission(body.submission_id):
            raise HTTPException(404, "submission not found")
        a = agent.assess(svc, body.submission_id, body.guidelines, actor="n8n")
        return {k: a[k] for k in ("submission_id", "patient_id", "route", "final_level", "rule_level",
                                  "ai_level", "risk_score", "summary", "engine")}

    @app.post("/api/internal/route/chatbot", dependencies=[Depends(internal)])
    def i_chatbot(body: SubmissionRef):
        try:
            return workflow.route_to_chatbot(svc, body.submission_id, actor="n8n")
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/internal/route/review", dependencies=[Depends(internal)])
    def i_review(body: ReviewIn):
        try:
            return workflow.route_to_review(svc, body.submission_id, body.resume_url, actor="n8n")
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/internal/notify", dependencies=[Depends(internal)])
    def i_notify(body: NotifyIn):
        return workflow.dispatch_notification(svc, body.model_dump(exclude_none=True))

    @app.post("/api/internal/monitoring/scan", dependencies=[Depends(internal)])
    def i_scan():
        return workflow.monitoring_scan(svc)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _safe_orchestrate(svc: Services, submission_id: int) -> None:
    try:
        workflow.orchestrate(svc, submission_id)
    except Exception:  # already logged + audited; keep the server alive
        pass

