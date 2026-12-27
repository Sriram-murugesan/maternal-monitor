"""Authentication and role-based access control.

* Passwords: PBKDF2-HMAC-SHA256, 200k iterations, 16-byte random salt (stdlib only).
* Sessions: random 256-bit token in an HttpOnly, SameSite=Strict cookie; only its SHA-256 hash is stored.
* Lockout: 5 failed logins for a username -> locked for 5 minutes.
* Roles: patient, nurse, doctor, admin. Every API route declares which roles may call it.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request

from .db import now_iso

ROLES = ("patient", "nurse", "doctor", "admin")
COOKIE = "mam_session"
SESSION_HOURS = 8
ITERATIONS = 200_000
MAX_FAILS, LOCK_SECONDS = 5, 300

AUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('patient','nurse','doctor','admin')),
    display_name TEXT NOT NULL,
    patient_id TEXT REFERENCES patients(id),
    active INTEGER DEFAULT 1,
    created_at TEXT, last_login TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT, expires_at TEXT
);
"""

_fails: dict[str, list[float]] = {}
_fails_lock = threading.Lock()
_MAX_TRACKED = 10_000


# ---------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(calc.hex(), digest)
    except (ValueError, TypeError):
        return False


def validate_password(password: str, username: str | None = None, current: str | None = None) -> None:
    if len(password.strip()) < 10:
        raise ValueError("password must be at least 10 characters (not counting spaces)")
    if not any(c.isalpha() for c in password) or not any(not c.isalpha() and not c.isspace() for c in password):
        raise ValueError("password must mix letters with numbers or symbols")
    if len(set(password)) < 5:
        raise ValueError("password is too repetitive")
    if username and len(username) >= 3 and username.lower() in password.lower():
        raise ValueError("password must not contain the username")
    if current is not None and password == current:
        raise ValueError("new password must be different from the current one")


def generate_password() -> str:
    while True:  # ~16 chars, letters/digits/-_; retry until it meets the policy
        pw = secrets.token_urlsafe(12)
        try:
            validate_password(pw)
            return pw
        except ValueError:
            continue


# ---------------------------------------------------------------- users
def create_user(db, username: str, password: str, role: str, display_name: str,
                patient_id: str | None = None) -> int:
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    if role == "patient" and not patient_id:
        raise ValueError("patient accounts must be linked to a patient record")
    if role != "patient":
        patient_id = None
    if patient_id and not db.patient(patient_id):
        raise ValueError(f"patient {patient_id} not found")
    if db.one("SELECT id FROM users WHERE username = ?", (username,)):
        raise ValueError("username already exists")
    if patient_id and db.one("SELECT id FROM users WHERE patient_id = ? AND active = 1", (patient_id,)):
        raise ValueError(f"patient {patient_id} already has a login")
    validate_password(password, username=username)
    return db.insert("users", {
        "username": username.strip(), "password_hash": hash_password(password), "role": role,
        "display_name": display_name.strip(), "patient_id": patient_id, "active": 1, "created_at": now_iso()})


def public_user(u: dict) -> dict:
    return {k: u.get(k) for k in ("id", "username", "role", "display_name", "patient_id", "active",
                                  "created_at", "last_login")}


# ---------------------------------------------------------------- login / sessions
def _locked(username: str) -> bool:
    with _fails_lock:
        recent = [t for t in _fails.get(username.lower(), []) if time.time() - t < LOCK_SECONDS]
        _fails[username.lower()] = recent
        return len(recent) >= MAX_FAILS


def _record_fail(username: str) -> None:
    with _fails_lock:
        if len(_fails) > _MAX_TRACKED:  # drop stale entries so unknown usernames can't grow this forever
            now = time.time()
            for k in [k for k, v in _fails.items() if not v or now - v[-1] > LOCK_SECONDS]:
                del _fails[k]
        _fails.setdefault(username.lower(), []).append(time.time())


def clear_fails(username: str) -> None:
    with _fails_lock:
        _fails.pop(username.lower(), None)


def check_not_locked(db, username: str) -> None:
    if _locked(username):
        db.audit(f"user:{username}", "login_locked", "user", username)
        raise HTTPException(429, "too many failed attempts - try again in 5 minutes")


def login(db, username: str, password: str) -> tuple[str, dict]:
    check_not_locked(db, username)
    user = db.one("SELECT * FROM users WHERE username = ?", (username,))
    # Always run exactly one hash so response time doesn't reveal whether the username exists.
    ok = verify_password(password, user["password_hash"] if user else _DUMMY_HASH)
    if not user or not ok or not user["active"]:
        _record_fail(username)
        db.audit(f"user:{username}", "login_failed", "user", username)
        raise HTTPException(401, "invalid username or password")
    clear_fails(username)
    db.conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now_iso(),))
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(hours=SESSION_HOURS)).replace(microsecond=0).isoformat()
    db.insert("sessions", {"token_hash": _h(token), "user_id": user["id"], "created_at": now_iso(),
                           "expires_at": expires})
    db.update("users", user["id"], {"last_login": now_iso()})
    db.audit(f"{user['role']}:{user['username']}", "login", "user", user["id"])
    return token, user


_DUMMY_HASH = hash_password(secrets.token_hex(16))


def logout(db, token: str | None) -> None:
    if token:
        db.conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_h(token),))
        db.conn.commit()


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def user_from_request(db, request: Request) -> dict | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    row = db.one("""SELECT u.*, s.expires_at FROM sessions s JOIN users u ON u.id = s.user_id
                    WHERE s.token_hash = ?""", (_h(token),))
    if not row or not row["active"] or row["expires_at"] < now_iso():
        return None
    return row


def actor(user: dict) -> str:
    return f"{user['role']}:{user['username']}"


def ensure_patient_access(user: dict, patient_id: str) -> None:
    """Patients may only touch their own record; clinicians may touch any; admins none (clinical data)."""
    if user["role"] == "patient" and user["patient_id"] != patient_id:
        raise HTTPException(403, "you can only access your own record")
    if user["role"] == "admin":
        raise HTTPException(403, "administrators cannot access clinical records")
