"""Create demo login accounts for every portal (synthetic data only).

    python -m scripts.create_users            # create missing accounts, keep existing ones
    python -m scripts.create_users --rotate   # also reset passwords of existing demo accounts

Random passwords are generated (never hard-coded) and written to var/demo-credentials.txt (mode 600).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from app import auth
from app.config import Settings
from app.db import Database

STAFF = [
    ("admin", "admin", "System Administrator"),
    ("dr.rivera", "doctor", "Dr. A. Rivera (synthetic)"),
    ("dr.osei", "doctor", "Dr. K. Osei (synthetic)"),
    ("dr.chen", "doctor", "Dr. M. Chen (synthetic)"),
    ("nurse.priya", "nurse", "Nurse Priya (synthetic)"),
    ("nurse.james", "nurse", "Nurse James (synthetic)"),
]


def ensure_users(db: Database, settings: Settings, rotate: bool = False) -> Path:
    with db.lock:
        db.conn.executescript(auth.AUTH_SCHEMA)
        db.conn.commit()

    wanted = list(STAFF) + [(p["id"].lower().replace("-", ""), "patient", p["name"], p["id"])
                            for p in db.query("SELECT id, name FROM patients ORDER BY id")]
    out = Path(settings.db_path).parent / "demo-credentials.txt"
    known = {}  # passwords issued earlier, so the file stays complete
    if out.exists():
        for line in out.read_text().splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[0] in auth.ROLES and parts[2] != "(unchanged)":
                known[parts[1]] = parts[2]
    lines, changed = [], []
    for username, role, name, *pid in wanted:
        existing = db.one("SELECT * FROM users WHERE username = ?", (username,))
        password = auth.generate_password() + "9"
        if existing and not rotate:
            lines.append((role, username, known.get(username, "(unchanged)"), name))
            continue
        if existing:
            db.update("users", existing["id"], {"password_hash": auth.hash_password(password), "active": 1})
            db.conn.execute("DELETE FROM sessions WHERE user_id = ?", (existing["id"],))
            db.conn.commit()
        else:
            auth.create_user(db, username, password, role, name, pid[0] if pid else None)
        db.audit("system", "demo_user_" + ("rotated" if existing else "created"), "user", username)
        lines.append((role, username, password, name))
        changed.append(username)

    order = {r: i for i, r in enumerate(("admin", "doctor", "nurse", "patient"))}
    if changed:
        text = "Maternal AI Monitor - demo logins (synthetic data). Sign in at http://localhost:8000/login\n\n"
        text += f"{'ROLE':8} {'USERNAME':14} {'PASSWORD':16} NAME\n"
        for role, u, pw, name in sorted(lines, key=lambda l: (order[l[0]], l[1])):
            text += f"{role:8} {u:14} {pw:16} {name}\n"
        if any(l[2] == "(unchanged)" for l in lines):
            text += "\n(unchanged) = existing account kept; run with --rotate to issue new passwords for all.\n"
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(out, 0o600)
    print(f"Login accounts: {len(changed)} created/updated, {len(lines) - len(changed)} unchanged. "
          f"Credentials: {out}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rotate", action="store_true", help="reset passwords of existing demo accounts")
    args = ap.parse_args()
    settings = Settings()
    ensure_users(Database(settings.db_path), settings, args.rotate)


if __name__ == "__main__":
    sys.exit(main())
