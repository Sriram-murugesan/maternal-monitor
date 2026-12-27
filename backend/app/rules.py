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

# Free-text red flags, scanned in chat messages AND check-in notes before any LLM sees them.
# Deliberately broad: a false positive costs a clinician a look, a false negative can cost a life.
# Codes listed in NEVER_NEGATE are escalated even when phrased with a negation nearby.
TEXT_RED_FLAGS: list[tuple[str, str]] = [
    (r"\bbleed(s|ing|in)?\b|\bbled\b|ha?emorrhag|\bblood\b(?!\s*(pressure|test|tests|sugar|group|report|count|"
     r"work|glucose|level|levels|bank|type|donat|draw|reading))|blood clots?|\bclots\b|"
     r"soak(ed|ing)?( through)? (a |my |the )?(pad|pads|clothes)|spotting heav|heavy spotting|\bkhoon\b|"
     r"\bkhun\b", "vaginal_bleeding"),
    (r"seizure|convuls|\b(had|having|a|another) fits?\b|\bfitting\b|\bdaura\b", "seizure"),
    (r"(baby|bub|bachch?a)\b.{0,40}\b(not|stopped|isn'?t|hasn'?t|no longer|nahi|quiet|still)\b.{0,25}"
     r"(mov|kick|hil)|(can'?t|cannot|don'?t|do not|haven'?t|have not|not) (feel|felt|feeling) (the |my |any )?"
     r"(baby|kicks?|movements?)|(no|reduced|less|fewer|decreased) (fetal |foetal |baby )?(movements?|kicks?)|"
     r"(kicks?|movements?)\b.{0,25}\b(stopped|reduced|less|fewer|gone|slowed)|baby .{0,15}(very )?(quiet|still) "
     r"(today|since|all)|bachch?a hil(ta|na)? (nahi|band)", "reduced_fetal_movement"),
    (r"blur(red|ry)?\b.{0,12}vision|vision.{0,12}blur|flashing lights|seeing (spots|stars)|"
     r"(lost|losing|loss of) (my )?(vision|sight)|double vision", "visual_disturbance"),
    (r"(worst|severe|terrible|pounding|unbearable|very bad|splitting) headache|"
     r"headache (won'?t|will not|doesn'?t|does not) (go|stop)|tez sir ?dard", "severe_headache"),
    (r"chest pain|pain in (my )?chest|seene? (me|mein) dard", "chest_pain"),
    (r"(can'?t|cannot|hard to|trouble|difficulty|struggling to) breath|short(ness)? of breath|"
     r"saans (nahi|lene)", "shortness_of_breath"),
    (r"waters? (have |has )?(broke|broken|breaking|gone|burst)|leaking fluid|fluid (is )?(leak|gush)|"
     r"gush of (fluid|water)|pani (gir|nikal)", "fluid_leak"),
    (r"faint(ed|ing)?\b|passed out|black(ed)? out|collaps|unconscious|behosh", "fainting"),
    (r"kill (myself|my ?self)|suicid|end(ing)? (my life|it all|myself|everything)|self[- ]?harm|"
     r"(hurt|harm|cut)(ing)? myself|better off (dead|without me)|(want|wish|wanting|going) to die|wanna die|"
     r"(don'?t|do not) want to (live|be alive|wake up|be here)|no (reason|point) (to |in )?(live|living|"
     r"going on|being alive|carry on)|not worth (living|it anymore)|can'?t go on|(hurt|harm)(ing)? (the|my) baby|"
     r"overdos|(took|take|taking|swallow(ed)?) (all |a lot of |too many )?(my |the )?(pills|tablets)|"
     r"marna chah|mar ?ja(u|un|na)|jeena nahi|khud ko (khatam|nuksan|maar)|aatma ?hatya|khudkushi",
     "self_harm_thoughts"),
    (r"(severe|terrible|unbearable|very bad|worst) (abdominal|stomach|belly|tummy) pain|"
     r"(abdominal|stomach|belly|tummy) pain .{0,10}(severe|unbearable)", "severe_abdominal_pain"),
]
NEVER_NEGATE = {"self_harm_thoughts", "reduced_fetal_movement"}
_NEGATION = re.compile(r"\b(no|not|never|without|n'?t|nahi|denies)\b[^.!?,;]{0,12}$")
_BENIGN = re.compile(r"nose ?bleed(s|ing)?|bleeding gums|gums? (are |were |keep )?bleed(ing)?|"
                     r"fit(s)? of laugh|\bfit (body|and healthy)|keep(ing)? fit")
# Letters-only keywords catch spaced or punctuated spellings ("b l e e d i n g", "bleedin-g").
_COLLAPSED = {"bleeding": "vaginal_bleeding", "killmyself": "self_harm_thoughts", "suicid": "self_harm_thoughts",
              "wanttodie": "self_harm_thoughts", "endmylife": "self_harm_thoughts",
              "babynotmoving": "reduced_fetal_movement", "seizure": "seizure"}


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
    """Return symptom codes whose red-flag patterns appear in free text (chat messages, check-in notes)."""
    lowered = _BENIGN.sub(" ", (text or "").lower())
    found: set[str] = set()
    for pattern, code in TEXT_RED_FLAGS:
        for m in re.finditer(pattern, lowered):
            if code in NEVER_NEGATE or not _NEGATION.search(lowered[max(0, m.start() - 30):m.start()]):
                found.add(code)
                break
    collapsed = re.sub(r"[^a-z]", "", lowered)
    for word, code in _COLLAPSED.items():
        i = collapsed.find(word)
        if i >= 0 and code not in found:
            before = collapsed[max(0, i - 5):i]
            if code in NEVER_NEGATE or not before.endswith(("not", "no", "never", "nt")):
                found.add(code)
    return sorted(found)


def _days_between(a: str | None, b: str | None) -> float:
    from datetime import datetime, timezone
    try:
        end = datetime.fromisoformat(b) if b else datetime.now(timezone.utc)
        return abs((end - datetime.fromisoformat(a)).total_seconds()) / 86400
    except (TypeError, ValueError):
        return 0.0  # unknown dates: keep the old behaviour (compare with the last reading)


def evaluate(sub: dict, patient: dict | None = None, history: list[dict] | None = None) -> RuleResult:
    flags: list[Flag] = []
    add = lambda code, level, reason, topic: flags.append(Flag(code, level, reason, topic))  # noqa: E731

    sbp, dbp = sub.get("systolic"), sub.get("diastolic")
    symptoms = set(sub.get("symptoms") or [])
    raw_ga = sub.get("gestational_weeks")
    ga_known = raw_ga is not None and 0 < raw_ga <= 45
    ga = raw_ga if ga_known else 0
    # Check-in notes are scanned like chat messages: a red flag typed in free text must never be missed.
    note_flags = scan_text(sub.get("notes") or "") if sub.get("source") != "chat" else []
    symptoms |= set(note_flags)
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
    elif (sbp is not None and sbp < 90) or (dbp is not None and dbp < 50):
        add("hypotension", "medium", f"BP {sbp}/{dbp} is low", "danger signs")

    if patient and sbp and patient.get("baseline_sbp"):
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
    # Unknown gestational age is treated conservatively (as if past 26 weeks).
    if fm in {"reduced", "absent"} and (not ga_known or ga >= 26 or (fm == "absent" and ga >= 22)):
        when = f"at {ga:.0f} weeks" if ga_known else "(gestational age unknown)"
        add("reduced_fetal_movement", "high", f"Fetal movements {fm} {when}", "fetal movement")
    if "reduced_fetal_movement" in symptoms and (not ga_known or ga >= 26) \
            and not any(f.code == "reduced_fetal_movement" for f in flags):
        add("reduced_fetal_movement", "high", "Patient reports reduced fetal movement", "fetal movement")

    # --- Symptoms -------------------------------------------------------
    suppressed = 0
    for code in sorted(symptoms):
        if code not in SYMPTOMS:
            continue
        label, level, topic = SYMPTOMS[code]
        if code in PREECLAMPSIA_FEATURES and any(f.code in {"preeclampsia_features", "severe_hypertension"} for f in flags):
            suppressed += 1  # already covered by the combined BP flag (still counted in the score)
            continue
        if code == "contractions" and (not ga_known or ga < 37):
            label = f"{label} before 37 weeks (possible preterm labour)" if ga_known else \
                f"{label} (gestational age unknown)"
            level = "high"
        if code == "fluid_leak" and ga >= 37:
            level = "medium"
        if code == "excessive_thirst" and "gestational_diabetes" in conditions:
            level = "medium"
        add(code, level, label, topic)

    # Anything the chat guardrail picked up from free text is treated as urgent.
    if sub.get("source") == "chat" and symptoms:
        add("chat_red_flag", "high", "Patient described a warning sign in chat: \"" + str(sub.get("notes") or "")[:120] + "\"",
            "danger signs")
    if note_flags:
        add("notes_red_flag", "high", "Check-in notes mention a warning sign: " + ", ".join(note_flags), "danger signs")

    # --- Weight gain / trend from history ------------------------------
    history = history or []
    if sub.get("weight_kg") and history:
        prev = next((h for h in history if h.get("weight_kg")), None)
        if prev and _days_between(prev.get("created_at"), sub.get("created_at")) <= 14:
            gain = sub["weight_kg"] - prev["weight_kg"]
            if gain >= 2.0:
                add("rapid_weight_gain", "medium", f"Weight up {gain:.1f} kg since last reading (fluid retention?)",
                    "hypertension")
    recent_sbp = [h["systolic"] for h in history[:3] if h.get("systolic")]
    if sbp and len(recent_sbp) >= 2:
        if sbp > recent_sbp[0] > recent_sbp[1] and sbp - recent_sbp[1] >= 12:
            add("rising_bp_trend", "medium", f"Systolic rising across readings: {recent_sbp[1]} -> {recent_sbp[0]} -> {sbp}",
                "hypertension")

    # --- Risk-factor context (does not raise level on its own) ---------
    if "prior_preeclampsia" in conditions and raised_bp:
        add("history_preeclampsia", "medium", "History of pre-eclampsia with raised BP today", "hypertension")

    level = max_level(*(f.level for f in flags)) if flags else "low"
    weights = {"high": 45, "medium": 18, "low": 4}
    score = min(100, sum(weights[f.level] for f in flags) + weights["medium"] * suppressed)
    floor = {"low": 0, "medium": 34, "high": 67}[level]
    return RuleResult(level=level, score=max(score, floor), flags=flags)


def retrieval_query(sub: dict, rule: RuleResult) -> str:
    """Build a semantic search query from the findings, for the RAG step."""
    parts = [f.reason for f in rule.flags if f.level != "low"] or [f.reason for f in rule.flags]
    labels = [SYMPTOMS[c][0] for c in (sub.get("symptoms") or []) if c in SYMPTOMS]
    ga = sub.get("gestational_weeks")
    base = f"Pregnancy at {ga:.0f} weeks. " if ga else "Pregnancy. "
    text = base + "; ".join(parts + labels)
    if sub.get("notes"):  # notes steer retrieval only a little once there are structured findings
        text += ". Patient notes: " + str(sub["notes"])[:120 if (parts or labels) else 300]
    return text if (parts or labels or sub.get("notes")) else base + "routine antenatal check normal vitals self-care advice"
