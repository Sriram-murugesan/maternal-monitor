"""Deterministic clinical red-flag engine.

This is the safety floor of the system: the AI agent may *raise* the risk level
above what these rules produce, but can never lower it. Thresholds are loosely
modelled on commonly published antenatal warning signs (e.g. WHO ANC and ACOG
hypertension guidance) and are for demonstration only - they are NOT a validated
clinical decision tool.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

LEVELS = ["low", "medium", "high"]
LEVEL_RANK = {lvl: i for i, lvl in enumerate(LEVELS)}

# code -> (label, level the symptom alone triggers, guideline topic)
SYMPTOMS: dict[str, tuple[str, str, str]] = {
    "severe_headache": ("Severe or persistent headache", "medium", "hypertension"),
    "headache": ("Mild headache", "low", "common discomforts"),
    "visual_disturbance": ("Blurred vision / flashing lights", "medium", "hypertension"),
    "epigastric_pain": ("Pain under ribs / upper abdomen", "medium", "hypertension"),
    "swelling_face_hands": ("Sudden swelling of face or hands", "medium", "hypertension"),
    "swelling_feet": ("Swollen feet or ankles", "low", "common discomforts"),
    "shortness_of_breath": ("Shortness of breath", "high", "danger signs"),
    "chest_pain": ("Chest pain", "high", "danger signs"),
    "vaginal_bleeding": ("Vaginal bleeding", "high", "bleeding"),
    "spotting": ("Light spotting", "medium", "bleeding"),
    "fluid_leak": ("Fluid leaking from vagina", "high", "preterm labour"),
    "contractions": ("Regular contractions / tightening", "medium", "preterm labour"),
    "severe_abdominal_pain": ("Severe abdominal pain", "high", "danger signs"),
    "mild_abdominal_pain": ("Mild abdominal cramping", "low", "common discomforts"),
    "fever_chills": ("Fever or chills", "medium", "infection"),
    "dysuria": ("Burning when passing urine", "medium", "infection"),
    "nausea": ("Nausea", "low", "common discomforts"),
    "persistent_vomiting": ("Vomiting, can't keep fluids down", "medium", "common discomforts"),
    "dizziness": ("Dizziness", "low", "anaemia"),
    "fainting": ("Fainting / loss of consciousness", "high", "danger signs"),
    "seizure": ("Fits / convulsions", "high", "hypertension"),
    "severe_itching": ("Severe itching (palms/soles)", "medium", "cholestasis"),
    "excessive_thirst": ("Excessive thirst / urination", "low", "diabetes"),
    "low_mood": ("Low mood most days", "medium", "mental health"),
    "anxiety": ("Anxiety / worry", "low", "mental health"),
    "self_harm_thoughts": ("Thoughts of self-harm", "high", "mental health"),
    "back_pain": ("Back pain", "low", "common discomforts"),
    "heartburn": ("Heartburn", "low", "common discomforts"),
    "fatigue": ("Tiredness", "low", "anaemia"),
}

PREECLAMPSIA_FEATURES = {"severe_headache", "visual_disturbance", "epigastric_pain",
                         "swelling_face_hands", "shortness_of_breath"}

# Free-text red flags for the chatbot (patient messages are scanned before any LLM sees them).
TEXT_RED_FLAGS: list[tuple[str, str]] = [
    (r"\bbleed(ing)?\b|\bblood\b", "vaginal_bleeding"),
    (r"seizure|convuls|\bfit(s|ting)?\b", "seizure"),
    (r"(baby|bub)\b.*\b(not|stopped|isn'?t|hasn'?t|no longer)\b.*\b(mov|kick)|(can'?t|cannot|don'?t) feel (the |my )?baby|(no|reduced|less) (fetal |baby )?movement",
     "reduced_fetal_movement"),
    (r"blurr(ed|y) vision|flashing lights|seeing (spots|stars)", "visual_disturbance"),
    (r"worst headache|severe headache|headache (won'?t|will not) go", "severe_headache"),
    (r"chest pain", "chest_pain"),
    (r"(can'?t|cannot|hard to|trouble|difficulty) breath|short(ness)? of breath", "shortness_of_breath"),
    (r"water(s)? (broke|broken|breaking)|leaking fluid|fluid leak", "fluid_leak"),
    (r"faint(ed|ing)?\b|passed out|black(ed)? out", "fainting"),
    (r"kill myself|suicid|end (my|it all)|self[- ]harm|hurt myself|harm myself|better off dead|"
     r"(want|wish|wanting) to die|(don'?t|do not) want to (live|be alive|wake up)|no (reason|point) (to|in) (live|living)|"
     r"can'?t go on|(hurt|harm)(ing)? (the|my) baby|(hurting|harming) myself", "self_harm_thoughts"),
    (r"severe (abdominal|stomach|belly) pain", "severe_abdominal_pain"),
]


@dataclass
class Flag:
    code: str
    level: str
    reason: str
    topic: str


@dataclass
class RuleResult:
    level: str
    score: int
    flags: list[Flag]

    def to_dict(self) -> dict:
        return {"level": self.level, "score": self.score, "flags": [asdict(f) for f in self.flags]}


def max_level(*levels: str | None) -> str:
    valid = [lvl for lvl in levels if lvl in LEVEL_RANK]
    return max(valid, key=LEVEL_RANK.__getitem__) if valid else "low"


def scan_text(text: str) -> list[str]:
    """Return symptom codes whose red-flag patterns appear in free text."""
    lowered = (text or "").lower()
    return sorted({code for pattern, code in TEXT_RED_FLAGS if re.search(pattern, lowered)})


def evaluate(sub: dict, patient: dict | None = None, history: list[dict] | None = None) -> RuleResult:
    flags: list[Flag] = []
    add = lambda code, level, reason, topic: flags.append(Flag(code, level, reason, topic))  # noqa: E731

    sbp, dbp = sub.get("systolic"), sub.get("diastolic")
    symptoms = set(sub.get("symptoms") or [])
    ga = sub.get("gestational_weeks") or 0
    conditions = set((patient or {}).get("conditions") or [])

    # --- Blood pressure / pre-eclampsia --------------------------------
    severe_bp = (sbp or 0) >= 160 or (dbp or 0) >= 110
    raised_bp = (sbp or 0) >= 140 or (dbp or 0) >= 90
    pe_symptoms = symptoms & PREECLAMPSIA_FEATURES
    if severe_bp:
        add("severe_hypertension", "high", f"BP {sbp}/{dbp} is in the severe range (>=160/110)", "hypertension")
    elif raised_bp and pe_symptoms:
        add("preeclampsia_features", "high",
            f"BP {sbp}/{dbp} with {', '.join(sorted(pe_symptoms))}: possible pre-eclampsia with severe features",
            "hypertension")
    elif raised_bp:
        add("hypertension", "medium", f"BP {sbp}/{dbp} is raised (>=140/90)", "hypertension")
    elif (sbp is not None and sbp < 90) and (dbp is not None and dbp < 60):
        add("hypotension", "medium", f"BP {sbp}/{dbp} is low", "danger signs")

    if patient and sbp and patient.get("baseline_sbp") and not raised_bp:
        if sbp - patient["baseline_sbp"] >= 20:
            add("bp_rise_from_baseline", "medium",
                f"Systolic {sbp} is {sbp - patient['baseline_sbp']} mmHg above baseline", "hypertension")

    # --- Other vitals ---------------------------------------------------
    hr = sub.get("heart_rate")
    if hr is not None:
        if hr > 120:
            add("tachycardia", "high", f"Heart rate {hr} bpm (>120)", "danger signs")
        elif hr >= 100:
            add("raised_heart_rate", "medium", f"Heart rate {hr} bpm (100-120)", "danger signs")

    temp = sub.get("temperature")
    if temp is not None:
        if temp >= 38.0:
            add("fever", "high", f"Temperature {temp} C (>=38.0)", "infection")
        elif temp >= 37.5:
            add("low_grade_fever", "medium", f"Temperature {temp} C (37.5-37.9)", "infection")

    spo2 = sub.get("spo2")
    if spo2 is not None and spo2 < 95:
        add("low_oxygen", "high", f"Oxygen saturation {spo2}% (<95)", "danger signs")

    glucose = sub.get("glucose")
    if glucose is not None:
        if glucose < 60:
            add("hypoglycaemia", "high", f"Glucose {glucose} mg/dL (<60)", "diabetes")
        elif glucose >= 200:
            add("severe_hyperglycaemia", "high", f"Glucose {glucose} mg/dL (>=200)", "diabetes")
        elif glucose >= 140:
            add("hyperglycaemia", "medium", f"Glucose {glucose} mg/dL (>=140)", "diabetes")

    # --- Fetal movement -------------------------------------------------
    fm = (sub.get("fetal_movement") or "").lower()
    if ga >= 26 and fm in {"reduced", "absent"}:
        add("reduced_fetal_movement", "high", f"Fetal movements {fm} at {ga:.0f} weeks", "fetal movement")
    if "reduced_fetal_movement" in symptoms and ga >= 26 and not any(f.code == "reduced_fetal_movement" for f in flags):
        add("reduced_fetal_movement", "high", "Patient reports reduced fetal movement", "fetal movement")

    # --- Symptoms -------------------------------------------------------
    for code in sorted(symptoms):
        if code not in SYMPTOMS:
            continue
        label, level, topic = SYMPTOMS[code]
        if code in PREECLAMPSIA_FEATURES and any(f.code in {"preeclampsia_features", "severe_hypertension"} for f in flags):
            continue  # already covered by the combined BP flag
        if code == "contractions" and 20 <= ga < 37:
            level, label = "high", f"{label} before 37 weeks (possible preterm labour)"
        if code == "fluid_leak" and ga >= 37:
            level = "medium"
        if code == "excessive_thirst" and "gestational_diabetes" in conditions:
            level = "medium"
        add(code, level, label, topic)

    # Anything the chat guardrail picked up from free text is treated as urgent.
    if sub.get("source") == "chat" and symptoms:
        add("chat_red_flag", "high", "Patient described a warning sign in chat: \"" + str(sub.get("notes") or "")[:120] + "\"",
            "danger signs")

    # --- Weight gain / trend from history ------------------------------
    history = history or []
    if sub.get("weight_kg") and history:
        prev = next((h for h in history if h.get("weight_kg")), None)
        if prev:
            gain = sub["weight_kg"] - prev["weight_kg"]
            if gain >= 2.0:
                add("rapid_weight_gain", "medium", f"Weight up {gain:.1f} kg since last reading (fluid retention?)",
                    "hypertension")
    recent_sbp = [h["systolic"] for h in history[:3] if h.get("systolic")]
    if sbp and len(recent_sbp) >= 2 and not raised_bp:
        if sbp > recent_sbp[0] > recent_sbp[1] and sbp - recent_sbp[1] >= 12:
            add("rising_bp_trend", "medium", f"Systolic rising across readings: {recent_sbp[1]} -> {recent_sbp[0]} -> {sbp}",
                "hypertension")

    # --- Risk-factor context (does not raise level on its own) ---------
    if "prior_preeclampsia" in conditions and raised_bp:
        add("history_preeclampsia", "medium", "History of pre-eclampsia with raised BP today", "hypertension")

    level = max_level(*(f.level for f in flags)) if flags else "low"
    weights = {"high": 45, "medium": 18, "low": 4}
    score = min(100, sum(weights[f.level] for f in flags))
    floor = {"low": 0, "medium": 34, "high": 67}[level]
    return RuleResult(level=level, score=max(score, floor), flags=flags)


def retrieval_query(sub: dict, rule: RuleResult) -> str:
    """Build a semantic search query from the findings, for the RAG step."""
    parts = [f.reason for f in rule.flags if f.level != "low"] or [f.reason for f in rule.flags]
    labels = [SYMPTOMS[c][0] for c in (sub.get("symptoms") or []) if c in SYMPTOMS]
    ga = sub.get("gestational_weeks")
    base = f"Pregnancy at {ga:.0f} weeks. " if ga else "Pregnancy. "
    text = base + "; ".join(parts + labels)
    if sub.get("notes"):
        text += ". Patient notes: " + str(sub["notes"])[:300]
    return text if (parts or labels or sub.get("notes")) else base + "routine antenatal check normal vitals self-care advice"
