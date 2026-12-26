"""Generate SYNTHETIC patients + check-in history, index guidelines, and run fresh cases through the pipeline.

    python -m scripts.seed --reset            # wipe DB, seed, run 8 live cases through the agent
    python -m scripts.seed --reset --no-live  # history only (no Gemini calls)

All people, names, phone numbers and readings are fabricated. Stop the API first when using the
embedded Qdrant store (it allows only one process at a time).
"""
from __future__ import annotations

import argparse
import random
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import rules, workflow  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import Services  # noqa: E402

FIRST = ["Asha", "Bea", "Carmen", "Dana", "Efua", "Farah", "Grace", "Hana", "Ines", "Jia", "Kemi", "Lena",
         "Maya", "Nadia", "Olga", "Priya", "Quinn", "Rosa", "Sana", "Tara", "Uma", "Vera", "Wren", "Yara"]
LAST = ["Testperson", "Sampleton", "Demo", "Fictiva", "Synthia", "Mockley", "Placeholder", "Example"]
PHYSICIANS = ["Dr. A. Rivera (synthetic)", "Dr. K. Osei (synthetic)", "Dr. M. Chen (synthetic)"]

# archetype -> (conditions, baseline SBP/DBP, BP drift per week)
ARCHETYPES = {
    "routine": ([], (112, 72), 0.0),
    "chronic_htn": (["chronic_hypertension"], (134, 86), 0.5),
    "gdm": (["gestational_diabetes"], (116, 74), 0.0),
    "prior_pe": (["prior_preeclampsia"], (118, 76), 2.0),
    "rising_bp": (["first_pregnancy"], (110, 70), 5.0),
    "anxiety": (["anxiety_history"], (114, 72), 0.0),
    "preterm_risk": (["prior_preterm_birth"], (112, 70), 0.0),
}

# Fresh check-ins pushed through the full agentic pipeline: (patient index, overrides)
LIVE_CASES = [
    (7, {"systolic": 118, "diastolic": 74, "symptoms": ["heartburn"],
         "notes": "Heartburn after dinner most nights, otherwise feeling good."}),
    (4, {"systolic": 164, "diastolic": 108, "symptoms": ["severe_headache", "visual_disturbance"],
         "notes": "Headache since this morning, paracetamol didn't help, seeing sparkles."}),
    (2, {"systolic": 118, "diastolic": 76, "glucose": 168, "symptoms": ["excessive_thirst"],
         "notes": "Post-lunch reading high again, ate rice."}),
    (6, {"systolic": 116, "diastolic": 72, "fetal_movement": "reduced", "symptoms": [],
         "notes": "Baby quieter than usual today."}),
    (8, {"systolic": 112, "diastolic": 70, "symptoms": ["back_pain", "fatigue"],
         "notes": "Lower back ache after work."}),
    (5, {"systolic": 114, "diastolic": 74, "symptoms": ["low_mood", "anxiety"],
         "notes": "Feeling down most days for two weeks, not sleeping."}),
    (3, {"systolic": 146, "diastolic": 94, "symptoms": ["swelling_feet"], "weight_kg_delta": 2.4,
         "notes": "Ankles swollen."}),
    (1, {"systolic": 132, "diastolic": 84, "temperature": 38.3, "heart_rate": 108,
         "symptoms": ["fever_chills", "dysuria"], "notes": "Burning when I pee and shivering."}),
]


def make_patients(rng: random.Random) -> list[dict]:
    names = rng.sample(FIRST, len(FIRST))
    kinds = (["rising_bp", "chronic_htn", "gdm", "prior_pe", "rising_bp", "anxiety", "preterm_risk", "routine",
              "routine"] + rng.choices(list(ARCHETYPES), weights=[6, 2, 2, 1, 1, 1, 1], k=15))
    out = []
    for i, kind in enumerate(kinds):
        conditions, (sbp, dbp), drift = ARCHETYPES[kind]
        ga_today = rng.uniform(28, 36) if kind in ("rising_bp", "preterm_risk") else rng.uniform(22, 38)
        lmp = date.today() - timedelta(days=int(ga_today * 7))
        out.append({
            "id": f"P-{1001 + i}", "name": f"{names[i]} {rng.choice(LAST)}", "age": rng.randint(19, 42),
            "gravida": (g := rng.randint(1, 4)), "parity": rng.randint(0, g - 1),
            "lmp_date": lmp.isoformat(), "edd": (lmp + timedelta(days=280)).isoformat(),
            "conditions": conditions, "baseline_sbp": sbp + rng.randint(-4, 4), "baseline_dbp": dbp + rng.randint(-3, 3),
            "phone": f"+1-555-01{i:02d}", "preferred_language": "en",
            "assigned_physician": rng.choice(PHYSICIANS), "status": "active", "synthetic": 1,
            "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "_kind": kind, "_drift": drift,
        })
    return out


def reading(rng, p, when: datetime, weeks_ago: float, weight: float) -> dict:
    ga = (when.date() - date.fromisoformat(p["lmp_date"])).days / 7
    drift = p["_drift"] * max(0.0, 5 - weeks_ago)
    sbp = int(p["baseline_sbp"] + drift + rng.gauss(0, 4))
    dbp = int(p["baseline_dbp"] + drift * 0.6 + rng.gauss(0, 3))
    symptoms = []
    if rng.random() < 0.25:
        symptoms.append(rng.choice(["nausea", "back_pain", "heartburn", "fatigue", "swelling_feet", "headache"]))
    return {
        "patient_id": p["id"], "created_at": when.replace(microsecond=0).isoformat(), "gestational_weeks": round(ga, 1),
        "systolic": sbp, "diastolic": dbp, "heart_rate": int(rng.gauss(84, 6)),
        "temperature": round(rng.gauss(36.7, 0.2), 1), "spo2": rng.choice([97, 98, 98, 99]),
        "glucose": int(rng.gauss(118, 12)) if "gestational_diabetes" in p["conditions"] else None,
        "weight_kg": round(weight, 1), "fetal_movement": "normal" if ga >= 24 else "not_yet_felt",
        "symptoms": symptoms, "notes": None, "source": "seed", "status": "historical", "orchestrator": "seed",
    }


def seed(svc: Services, live: bool, rng: random.Random) -> None:
    db = svc.db
    patients = make_patients(rng)
    now = datetime.now(timezone.utc)
    for p in patients:
        db.insert("patients", {k: v for k, v in p.items() if not k.startswith("_")})
        weight = rng.uniform(58, 88)
        n = rng.randint(6, 12)
        gap_days = 5 if p["id"] == "P-1012" else 0  # one patient with missed check-ins
        for j in range(n, 0, -1):
            days_ago = j * rng.uniform(2.0, 3.0) + gap_days
            when = now - timedelta(days=days_ago, hours=rng.randint(0, 10))
            weight += rng.uniform(0.1, 0.5)
            r = reading(rng, p, when, days_ago / 7, weight)
            hist = db.history(p["id"], limit=5)
            res = rules.evaluate(r, {**p}, hist)
            db.insert("submissions", {**r, "rule_level": res.level, "final_level": res.level})
    db.audit("seed", "seeded", "population", "-", {"patients": len(patients)})
    print(f"seeded {len(patients)} synthetic patients with history")

    if not live:
        return
    for idx, overrides in LIVE_CASES:
        p = patients[idx]
        last = db.history(p["id"], limit=1)[0]
        weight = (last["weight_kg"] or 70) + overrides.pop("weight_kg_delta", 0.3)
        base = reading(rng, p, now - timedelta(minutes=rng.randint(5, 90)), 0, weight)
        base.update({"source": "portal", "status": "received", "orchestrator": None, **overrides})
        sub_id = db.insert("submissions", base)
        result = workflow.run_pipeline(svc, sub_id, orchestrator="seed-live")
        print(f"  {p['id']} ({p['_kind']}): submission {sub_id} -> {result['level']} -> {result['route']}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="delete the existing database first")
    ap.add_argument("--no-live", action="store_true", help="skip running fresh cases through the agent")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    settings = Settings()
    if args.reset and settings.db_path != ":memory:":
        Path(settings.db_path).unlink(missing_ok=True)
    svc = Services(settings)
    if svc.db.one("SELECT COUNT(*) AS n FROM patients")["n"]:
        sys.exit("database already has patients; use --reset to start over")
    info = svc.rag.ingest()
    print(f"indexed {info['chunks']} guideline chunks from {info['documents']} documents "
          f"(dense: {info['dense'] or 'none - lexical only'})")
    print(f"agent engine: {'Gemini ' + settings.gemini_model if svc.llm.enabled else 'offline rules (no GEMINI_API_KEY)'}")
    seed(svc, live=not args.no_live, rng=random.Random(args.seed))
    workflow.monitoring_scan(svc)
    from scripts.create_users import ensure_users
    ensure_users(svc.db, settings, rotate=True)


if __name__ == "__main__":
    main()
