/* Karu (Maternal AI Monitor) - role-based portals (patient / nurse / doctor / admin). Vanilla JS, no build step.
   The UI only hides what a role can't use; every API call is authorised again on the server. */
const $ = (sel, el = document) => el.querySelector(sel);
const app = $("#app");
const ROLE = document.body.dataset.role;
const state = { meta: null, me: null, selectedReview: null, nursePatient: null, adminPatients: [] };
const I = icon;

/* ------------------------------------------------------------------ helpers */
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : s);
const badge = (lvl) => `<span class="badge ${esc(lvl || "none")}"><i class="dot"></i>${esc(cap(lvl || "none"))}</span>`;
const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
const ago = (iso) => {
  if (!iso) return "—";
  const m = Math.round((Date.now() - new Date(iso)) / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m}m ago`;
  if (m < 1440) return `${Math.round(m / 60)}h ago`;
  return `${Math.round(m / 1440)}d ago`;
};
const initials = (name) => String(name || "?").replace(/^(Dr\.|Nurse)\s*/i, "").split(/\s+/).filter((w) => /^[A-Za-z]/.test(w)).slice(0, 2).map((w) => w[0]).join("").toUpperCase() || "?";
const symptomLabel = (code) => state.meta?.symptoms.find((s) => s.code === code)?.label || code;
const pretty = (s) => String(s || "").replaceAll("_", " ");
const ALERT_LABEL = { missed_checkin: "Missed check-in", bp_trend: "BP trending up", review_overdue: "Review overdue", escalated: "Escalated", due_soon: "Due soon", urgent_review: "Urgent review" };

function head(ic, title, sub = "", actions = "") {
  return `<div class="page-head"><div class="ph-icon">${I(ic)}</div><div><h1>${title}</h1>${sub ? `<p>${sub}</p>` : ""}</div>
    <span class="spacer"></span><div class="row">${actions}</div></div>`;
}
function cardHead(ic, title, link = "") { return `<div class="card-head">${I(ic)}<h2>${title}</h2>${link}</div>`; }
function kpi(ic, label, value, { tone = "", href = "", sub = "" } = {}) {
  const tag = href ? "a" : "div";
  return `<${tag} class="card kpi ${tone}" ${href ? `href="${href}"` : ""}><div class="kpi-icon">${I(ic)}</div>
    <div><div class="value">${value}</div><div class="label">${label}</div>${sub ? `<div class="small muted">${sub}</div>` : ""}</div></${tag}>`;
}
function qa(ic, title, sub, action, tone = "") {
  return `<button class="qa ${tone}" onclick="${action}"><div class="qa-icon">${I(ic)}</div><div><b>${title}</b><br><span>${sub}</span></div></button>`;
}
const empty = (ic, text) => `<div class="empty">${I(ic)}<div>${text}</div></div>`;
const person = (name, sub) => `<div class="person"><div class="avatar">${esc(initials(name))}</div><div><b>${esc(name)}</b><div class="small muted">${sub}</div></div></div>`;
const loading = () => `<div class="loading"><span class="spinner"></span></div>`;

const FIELD_NAMES = { systolic: "Systolic BP", diastolic: "Diastolic BP", heart_rate: "Heart rate", temperature: "Temperature",
  spo2: "Oxygen level", glucose: "Blood sugar", weight_kg: "Weight", notes: "Notes", symptoms: "Symptoms", message: "Message",
  password: "Password", new_password: "New password", username: "Username", display_name: "Display name", lmp_date: "Last period date" };
function readableErrors(detail) {
  return (Array.isArray(detail) ? detail : [detail]).map((e) => {
    const field = (e.loc || []).filter((x) => x !== "body").pop();
    const msg = String(e.msg || "is invalid").replace(/^Value error, /, "")
      .replace(/^Input should be (less|greater) than or equal to/, (m, w) => `must be ${w === "less" ? "at most" : "at least"}`);
    return field && FIELD_NAMES[field] ? `${FIELD_NAMES[field]} ${msg}` : msg.charAt(0).toUpperCase() + msg.slice(1);
  }).join(". ");
}
// Tie every visible label to its control, and name unlabelled search boxes, for screen readers.
new MutationObserver(() => {
  document.querySelectorAll(".field label:not([for])").forEach((l) => {
    const c = l.parentElement.querySelector("input[id], select[id], textarea[id]"); if (c) l.htmlFor = c.id;
  });
  document.querySelectorAll("input[placeholder]:not([aria-label]), textarea[placeholder]:not([aria-label])").forEach((i) => {
    if (!i.labels || !i.labels.length) i.setAttribute("aria-label", i.placeholder);
  });
}).observe(document.documentElement, { childList: true, subtree: true });

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, credentials: "same-origin", ...opts });
  if (res.status === 401 && !path.startsWith("/api/auth/change")) { location.href = "/login"; throw new Error("signed out"); }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail ? (typeof body.detail === "string" ? body.detail : readableErrors(body.detail)) : res.statusText);
  return body;
}
function toast(msg) {
  const t = $("#toast"); const bad = /^error|fail/i.test(msg);
  t.className = "toast" + (bad ? " err" : ""); t.innerHTML = I(bad ? "alert" : "check") + `<span>${esc(msg)}</span>`;
  t.hidden = true; void t.offsetWidth; t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 3500);
}
function openDrawer(html) { $("#drawer-body").innerHTML = html; $("#drawer").hidden = false; }
function closeDrawer() { $("#drawer").hidden = true; }
$("#drawer-close").onclick = closeDrawer;
$("#drawer").onclick = (e) => { if (e.target.id === "drawer") closeDrawer(); };
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

async function refreshChrome() {
  if (!["doctor", "nurse"].includes(ROLE)) return null;
  const s = await api("/api/stats");
  const set = (id, n) => { const el = $(id); if (el) { el.textContent = n; el.classList.toggle("zero", !n); } };
  set("#nav-reviews", s.pending_reviews); set("#nav-alerts", s.open_alerts);
  return s;
}
async function logout() { await fetch("/api/auth/logout", { method: "POST" }); location.href = "/login"; }
function changePassword() {
  openDrawer(`${head("key", "Change password", "At least 10 characters, mixing letters with numbers or symbols.")}
    <div class="card" style="max-width:440px">
      <div class="field"><label>Current password</label><input id="cp-old" type="password" autocomplete="current-password"></div>
      <div class="field"><label>New password</label><input id="cp-new" type="password" autocomplete="new-password"></div>
      <div class="field"><label>Repeat new password</label><input id="cp-new2" type="password" autocomplete="new-password"></div>
      <button class="primary" id="cp-go">${I("check")} Update password</button></div>`);
  $("#cp-go").onclick = async () => {
    if ($("#cp-new").value !== $("#cp-new2").value) return toast("Error: new passwords don't match");
    try {
      await api("/api/auth/change-password", { method: "POST", body: JSON.stringify({ current_password: $("#cp-old").value, new_password: $("#cp-new").value }) });
      closeDrawer(); toast("Password updated. Other sessions were signed out.");
    } catch (e) { toast("Error: " + e.message); }
  };
}

/* ------------------------------------------------------------------ Doctor overview */
async function viewOverview() {
  const [s, alerts, reviews] = await Promise.all([refreshChrome(), api("/api/alerts"), api("/api/reviews")]);
  const d = s.risk_distribution; const total = (d.high || 0) + (d.medium || 0) + (d.low || 0) || 1;
  const pct = (n) => ((n || 0) / total) * 100;
  const agree = s.ai_vs_physician.reduce((acc, r) => { acc.total += r.n; if (r.decision === "approve") acc.approved += r.n; return acc; }, { total: 0, approved: 0 });
  const h = new Date().getHours();
  app.innerHTML = `
    ${head("home", `Good ${h < 12 ? "morning" : h < 17 ? "afternoon" : "evening"}, ${esc(state.me.display_name.replace(" (synthetic)", ""))}`,
      s.urgent_pending ? `${s.urgent_pending} urgent case${s.urgent_pending > 1 ? "s" : ""} waiting for your decision` : "No urgent cases waiting",
      `<button class="primary" onclick="location.hash='#reviews'">${I("inbox")} Open review queue</button>`)}
    <div class="grid kpis">
      ${kpi("alert", "Urgent reviews", s.urgent_pending, { tone: s.urgent_pending ? "alert" : "good", href: "#reviews" })}
      ${kpi("inbox", "All pending reviews", s.pending_reviews, { tone: "accent", href: "#reviews" })}
      ${kpi("bell", "Open alerts", s.open_alerts, { href: "#alerts" })}
      ${kpi("users", "Active patients", s.patients, { href: "#patients" })}
      ${kpi("sparkle", "Answered by AI (low risk)", s.auto_responded)}
      ${kpi("check", "AI drafts approved as-is", agree.total ? Math.round((agree.approved / agree.total) * 100) + "%" : "—", { sub: `${agree.approved} of ${agree.total} decisions` })}
    </div>
    <div class="grid wide-left mt">
      <div class="card">
        ${cardHead("inbox", "Needs your attention", `<a href="#reviews">Open queue ${I("chevron", "sm")}</a>`)}
        ${reviews.length ? `<table>${reviews.slice(0, 6).map((r) => `<tr class="click" onclick="location.hash='#reviews/${r.id}'">
            <td>${person(r.name, esc(r.patient_id) + " · " + (r.gestational_weeks ?? "?") + " wks")}</td>
            <td><span class="badge ${esc(r.priority)}"><i class="dot"></i>${esc(cap(r.priority))}</span></td><td>${badge(r.current_level)}</td>
            <td class="small muted">${I("clock", "sm")} ${ago(r.created_at)}</td></tr>`).join("")}</table>` : empty("check", "All caught up. No pending reviews.")}
      </div>
      <div class="card">
        ${cardHead("chart", "Risk across patients")}
        <div class="bar">
          <span style="width:${pct(d.high)}%;background:var(--high)"></span>
          <span style="width:${pct(d.medium)}%;background:var(--med)"></span>
          <span style="width:${pct(d.low)}%;background:var(--low)"></span>
        </div>
        <div class="legend"><span><i style="background:var(--high)"></i>High ${d.high || 0}</span>
          <span><i style="background:var(--med)"></i>Medium ${d.medium || 0}</span><span><i style="background:var(--low)"></i>Low ${d.low || 0}</span></div>
        <div class="section">${cardHead("flow", "How cases reach you")}
          <p class="small muted">Check-in → n8n → safety rules + guideline search → Gemini agent →
          <b>low</b> answered by the AI chatbot · <b>medium/high</b> wait here for you → your decision resumes n8n and notifies the patient.</p></div>
      </div>
    </div>
    <div class="card mt">${cardHead("bell", "Recent alerts", `<a href="#alerts">All alerts ${I("chevron", "sm")}</a>`)}${alertsTable(alerts.slice(0, 5))}</div>`;
}

/* ------------------------------------------------------------------ Review queue (HITL) */
async function viewReviews(selected) {
  const reviews = await api("/api/reviews");
  refreshChrome();
  if (selected) state.selectedReview = Number(selected);
  if (!reviews.find((r) => r.id === state.selectedReview)) state.selectedReview = reviews[0]?.id ?? null;
  const doctor = ROLE === "doctor";
  app.innerHTML = `
    ${head("inbox", doctor ? "Review queue" : "Review status", doctor ? "Urgent cases first. Nothing clinical reaches the patient until you decide." : "Read-only. Doctors approve, edit or escalate these cases.",
      `<button onclick="showDecided()">${I("check")} Decided</button>`)}
    <div class="grid split">
      <div>${reviews.length ? reviews.map((r) => `
        <div class="queue-item ${esc(r.priority)} ${r.id === state.selectedReview ? "active" : ""}" onclick="location.hash='#reviews/${r.id}'">
          <div class="row"><strong>${esc(r.name)}</strong><span class="spacer"></span>${badge(r.current_level)}</div>
          <div class="meta-row"><span>${I("calendar")} ${r.gestational_weeks ?? "?"} wks</span><span>${I("gauge")} ${r.systolic ?? "—"}/${r.diastolic ?? "—"}</span><span>${I("clock")} ${ago(r.created_at)}</span></div>
          <div class="small" style="margin-top:6px;color:var(--muted)">${esc((r.summary || "").slice(0, 120))}${(r.summary || "").length > 120 ? "…" : ""}</div>
          <div class="row small" style="margin-top:8px"><span class="badge ${esc(r.priority)}"><i class="dot"></i>${esc(cap(r.priority))}</span>
            <span class="muted">due ${fmtTime(r.due_at)}</span></div>
        </div>`).join("") : `<div class="card">${empty("check", "Queue is empty.")}</div>`}
      </div>
      <div id="review-detail">${state.selectedReview ? `<div class="card">${loading()}</div>` : ""}</div>
    </div>`;
  if (state.selectedReview) renderReviewDetail(state.selectedReview);
}

function vitalsGrid(s) {
  const v = [
    ["gauge", "Blood pressure", s.systolic ? `${s.systolic}/${s.diastolic}` : null, s.systolic >= 140 || s.diastolic >= 90],
    ["heart", "Heart rate", s.heart_rate, s.heart_rate >= 100], ["thermo", "Temp °C", s.temperature, s.temperature >= 37.5],
    ["wind", "SpO₂ %", s.spo2, s.spo2 && s.spo2 < 95], ["droplet", "Glucose", s.glucose, s.glucose >= 140 || (s.glucose && s.glucose < 60)],
    ["scale", "Weight kg", s.weight_kg, false], ["baby", "Baby's movements", s.fetal_movement && pretty(s.fetal_movement), ["reduced", "absent"].includes(s.fetal_movement)],
    ["calendar", "Gestation", s.gestational_weeks ? `${s.gestational_weeks} wks` : null, false],
  ];
  return `<div class="vitals">${v.filter((x) => x[2] != null && x[2] !== "").map(([ic, k, val, bad]) =>
    `<div class="vital ${bad ? "bad" : ""}"><div class="k">${I(ic)}${k}</div><div class="v">${esc(val)}</div></div>`).join("")}</div>`;
}
function traceBlock(trace) {
  return `<div class="trace">${(trace || []).map((t) =>
    `<span class="tool">▸ ${esc(t.tool)}</span>${t.args && Object.keys(t.args).length ? " " + esc(JSON.stringify(t.args)) : ""}\n  ${esc(typeof t.result === "string" ? t.result : JSON.stringify(t.result))}`).join("\n")}</div>`;
}

async function renderReviewDetail(id) {
  const d = await api(`/api/reviews/${id}`);
  const { review: r, submission: s, assessment: a, patient: p } = d;
  const decided = r.status !== "pending";
  $("#review-detail").innerHTML = `<div class="enter">
    <div class="card">
      <div class="row">${person(p.name, `${esc(p.id)} · age ${p.age} · G${p.gravida}P${p.parity}`)}<span class="spacer"></span>
        <button class="ghost" onclick="showPatient('${esc(p.id)}')">${I("eye")} Full record</button></div>
      <div class="meta-row" style="margin:10px 0 14px"><span>${I("note")} ${esc((p.conditions || []).map(pretty).join(", ") || "no conditions")}</span>
        <span>${I("gauge")} baseline ${p.baseline_sbp}/${p.baseline_dbp}</span><span>${I("clock")} ${fmtTime(s.created_at)} via ${esc(s.source)}</span><span>${I("flow")} ${esc(s.orchestrator || "—")}</span></div>
      ${vitalsGrid(s)}
      ${(s.symptoms || []).length ? `<div class="section"><h4>Reported symptoms</h4><div class="chips">${s.symptoms.map((c) => `<span class="badge">${esc(symptomLabel(c))}</span>`).join("")}</div></div>` : ""}
      ${s.notes ? `<div class="section"><h4>Patient's words</h4><div class="notice">${I("chat")}<div>“${esc(s.notes)}”</div></div></div>` : ""}
    </div>
    <div class="card mt">
      <div class="card-head">${I("sparkle")}<h2>AI assessment</h2><span class="spacer"></span>
        <span class="row small muted">rules ${badge(a.rule_level)} AI ${badge(a.ai_level)} → final ${badge(a.risk_level)}</span></div>
      <p>${esc(a.summary)}</p>
      <div class="grid two section">
        <div><h4>Red flags (safety rules)</h4><ul class="flags">${(a.flags || []).map((f) => `<li>${badge(f.level)}<span>${esc(f.reason)}</span></li>`).join("") || "<li class='muted'>none</li>"}</ul></div>
        <div><h4>Key findings</h4><ul>${(a.key_findings || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      </div>
      <div class="section"><h4>Recommended actions</h4><ul>${(a.recommended_actions || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      <div class="section"><h4>${I("book", "sm")} Guideline evidence</h4><ul class="evidence">${(a.retrieved || []).map((g) => `<li><span class="badge">${esc(g.publisher || "")}${g.year ? " " + esc(g.year) : ""}</span>
          <span>${g.url ? `<a href="${esc(g.url)}" target="_blank" rel="noopener">${esc(g.title)}</a>` : esc(g.title)} <span class="muted">· ${esc(g.section)}</span></span></li>`).join("")}</ul></div>
      <details><summary>${I("list", "sm")} Agent trace · ${(a.agent_trace || []).length} steps · ${esc(a.engine)}</summary>${traceBlock(a.agent_trace)}</details>
    </div>
    <div class="card mt">
      ${cardHead(decided ? "check" : "steth", decided ? "Decision" : "Your decision")}
      ${!decided && ROLE !== "doctor" ? `<div class="notice warn">${I("clock")}<div>Awaiting a physician's decision. Only a holding message has been sent to the patient.
        ${r.priority === "urgent" ? `<br><b>Urgent</b> · due ${fmtTime(r.due_at)}. If the doctor hasn't responded, escalate by phone per protocol.` : ""}</div></div>` :
      decided ? `<div class="row" style="margin-bottom:10px">${badge(r.final_level)} <b style="text-transform:capitalize">${esc(r.decision)}</b>
          <span class="muted small">by ${esc(r.physician)} · ${fmtTime(r.decided_at)}${r.resume_url ? ` · n8n resumed: ${r.n8n_notified ? "yes" : "no"}` : ""}</span></div>
        <div class="msg physician"><div class="who-icon">${I("steth")}</div><div class="bubble">${esc(r.final_message)}</div></div>
        ${r.physician_notes ? `<p class="small muted section">${I("note", "sm")} ${esc(r.physician_notes)}</p>` : ""}` : `
      <div class="notice" style="margin-bottom:14px">${I("info")}<div class="small">The patient has only received a holding message. Edit the AI draft if needed, then choose an action.</div></div>
      <div class="field"><label>Message to patient (AI draft)</label><textarea id="dec-msg">${esc(a.patient_message)}</textarea></div>
      <div class="form-grid" style="grid-template-columns: 1fr 1fr">
        <div class="field"><label>Final risk level</label><select id="dec-level">${["low", "medium", "high"].map((l) => `<option ${l === a.risk_level ? "selected" : ""}>${l}</option>`).join("")}</select></div>
        <div class="field"><label>Internal note (optional)</label><input id="dec-notes" placeholder="Not shown to patient"></div>
      </div>
      <div class="decision-bar">
        <button class="approve" onclick="decide(${r.id},'approve')">${I("check")} Approve & send</button>
        <button onclick="decide(${r.id},'modify')">${I("edit")} Send my edit</button>
        <span class="spacer"></span>
        <button class="danger" onclick="decide(${r.id},'escalate')">${I("arrowup")} Escalate to urgent care</button>
      </div>
      <p class="small muted section">${I("edit", "sm")} Signed as <b>${esc(state.me.display_name)}</b></p>`}
    </div></div>`;
}

async function decide(id, decision) {
  const original = (await api(`/api/reviews/${id}`)).assessment.patient_message;
  const message = $("#dec-msg").value.trim();
  if (decision === "approve" && message !== original) decision = "modify";
  if (decision === "escalate" && !confirm("Escalate: the patient will be told to attend urgent care now and on-call is paged. Continue?")) return;
  try {
    const out = await api(`/api/reviews/${id}/decision`, { method: "POST", body: JSON.stringify({
      decision, notes: $("#dec-notes").value, final_level: $("#dec-level").value, message: decision === "approve" ? null : message || null }) });
    toast(`Sent to patient · ${out.decision}${out.n8n_resumed ? " · n8n resumed" : ""}`);
    state.selectedReview = null; location.hash = "#reviews"; route();
  } catch (e) { toast("Error: " + e.message); }
}

async function showDecided() {
  const rows = await api("/api/reviews?status=decided");
  openDrawer(`${head("check", "Decided reviews", `${rows.length} decision${rows.length === 1 ? "" : "s"}`)}
    <div class="card">${rows.length ? `<table><tr><th>Patient</th><th>AI</th><th>Final</th><th>Decision</th><th>By</th><th>When</th></tr>
    ${rows.map((r) => `<tr class="click" onclick="closeDrawer();location.hash='#reviews/${r.id}';renderReviewDetail(${r.id})">
      <td><b>${esc(r.name)}</b></td><td>${badge(r.ai_level)}</td><td>${badge(r.final_level)}</td><td style="text-transform:capitalize">${esc(r.decision)}</td>
      <td class="small">${esc(r.physician)}</td><td class="small muted">${fmtTime(r.decided_at)}</td></tr>`).join("")}</table>` : empty("inbox", "None yet")}</div>`);
}

/* ------------------------------------------------------------------ Patients */
async function viewPatients() {
  app.innerHTML = `${head("users", "Patients", "Sorted by current risk. Click a row to open the full record.",
      `<div class="searchbox">${I("search")}<input id="pq" placeholder="Search name or ID"></div>
       <select id="pl" aria-label="Filter by risk level"><option value="">All levels</option><option>high</option><option>medium</option><option>low</option></select>`)}
    <div class="card" id="ptable">${loading()}</div>`;
  const load = async () => {
    const q = new URLSearchParams({ q: $("#pq").value, level: $("#pl").value });
    const rows = await api("/api/patients?" + q);
    $("#ptable").innerHTML = rows.length ? `<div class="table-wrap"><table><tr><th>Patient</th><th>Gestation</th><th>Conditions</th><th>Last BP</th><th>Last check-in</th><th>Risk</th><th></th></tr>
      ${rows.map((p) => `<tr class="click" onclick="showPatient('${esc(p.id)}')">
        <td>${person(p.name, esc(p.id) + " · " + esc((p.assigned_physician || "").replace(" (synthetic)", "")))}</td>
        <td class="num">${p.gestational_weeks ?? "—"} wks</td><td class="small">${esc((p.conditions || []).map(pretty).join(", ") || "—")}</td>
        <td class="num">${p.last_sbp ? `${p.last_sbp}/${p.last_dbp}` : "—"}</td><td class="small muted">${ago(p.last_checkin)}</td>
        <td>${badge(p.last_level)}</td>
        <td class="row small">${p.pending_reviews ? `<span class="badge medium" title="Pending reviews">${I("inbox", "sm")} ${p.pending_reviews}</span>` : ""}${p.open_alerts ? `<span class="badge high" title="Open alerts">${I("bell", "sm")} ${p.open_alerts}</span>` : ""}</td></tr>`).join("")}</table></div>`
      : empty("search", "No patients match");
  };
  $("#pq").oninput = load; $("#pl").onchange = load;
  await load();
}

function bpChart(subs) {
  const pts = subs.filter((s) => s.systolic).slice().reverse();
  if (pts.length < 2) return empty("chart", "Not enough readings for a trend yet.");
  const W = 820, H = 200, P = 30;
  const t0 = new Date(pts[0].created_at), t1 = new Date(pts[pts.length - 1].created_at);
  const x = (s) => P + ((new Date(s.created_at) - t0) / Math.max(1, t1 - t0)) * (W - 2 * P);
  const y = (v) => H - P - ((v - 50) / (190 - 50)) * (H - 2 * P);
  const line = (k, color) => `<polyline fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round" points="${pts.map((s) => `${x(s)},${y(s[k])}`).join(" ")}"/>` +
    pts.map((s) => `<circle cx="${x(s)}" cy="${y(s[k])}" r="3" fill="${s.final_level === "high" ? "var(--high)" : s.final_level === "medium" ? "var(--med)" : color}"><title>${fmtTime(s.created_at)}: ${s.systolic}/${s.diastolic}</title></circle>`).join("");
  const guide = (v, label) => `<line x1="${P}" x2="${W - P}" y1="${y(v)}" y2="${y(v)}" stroke="var(--high)" stroke-dasharray="3 5" opacity=".35"/><text x="${W - P + 3}" y="${y(v) + 3}">${label}</text>`;
  return `<svg class="chart" viewBox="0 0 ${W} ${H}" width="100%">
    ${guide(160, "160")}${guide(140, "140")}${guide(90, "90")}
    ${line("systolic", "var(--accent)")}${line("diastolic", "var(--info)")}
    <text x="${P}" y="${H - 8}">${fmtTime(pts[0].created_at)}</text><text x="${W - P - 80}" y="${H - 8}">${fmtTime(pts[pts.length - 1].created_at)}</text></svg>
    <div class="legend"><span><i style="background:var(--accent)"></i>Systolic</span><span><i style="background:var(--info)"></i>Diastolic</span><span>Dashed lines: 140 / 90 / 160 thresholds</span></div>`;
}

const SENDER = { ai: ["sparkle", "AI assistant"], physician: ["steth", "Doctor"], system: ["bell", "Care team"], patient: ["user", "Patient"] };
function messagesHtml(msgs) {
  return msgs.slice().reverse().map((m) => {
    const [ic, who] = SENDER[m.sender] || ["chat", m.sender];
    const label = m.sender === "patient" && ROLE === "patient" ? "" : who + " · ";
    return `<div class="msg ${esc(m.sender)}"><div class="who-icon">${I(ic)}</div><div class="bubble">${esc(m.body)}
      <div class="meta">${label}${fmtTime(m.created_at)}${m.meta?.citations?.length ? " · sources: " + esc(m.meta.citations.slice(0, 2).join("; ")) : ""}</div></div></div>`;
  }).join("") || empty("chat", "No messages yet");
}

async function showPatient(id) {
  openDrawer(loading());
  const d = await api(`/api/patients/${id}`);
  const p = d.patient;
  openDrawer(`
    <div class="page-head">${person(p.name, `${esc(p.id)} · age ${p.age} · G${p.gravida}P${p.parity}`)}<span class="badge">synthetic</span></div>
    <div class="grid kpis">
      ${kpi("calendar", "Gestation", `${p.gestational_weeks} wks`, { tone: "accent", sub: "due " + esc(p.edd) })}
      ${kpi("gauge", "Baseline BP", `${p.baseline_sbp}/${p.baseline_dbp}`)}
      ${kpi("steth", "Physician", esc((p.assigned_physician || "—").replace(" (synthetic)", "")))}
    </div>
    <p class="small muted section">${I("note", "sm")} ${esc((p.conditions || []).map(pretty).join(", ") || "No recorded conditions")}</p>
    <div class="card mt">${cardHead("chart", "Blood pressure trend")}${bpChart(d.submissions)}</div>
    <div class="grid two mt">
      <div class="card">${cardHead("chat", "Messages")}<div class="chat">${messagesHtml(d.messages)}</div></div>
      <div class="card">${cardHead("bell", "Alerts")}${alertsTable(d.alerts, true)}</div>
    </div>
    <div class="card mt">${cardHead("list", "Check-in history")}<div class="table-wrap">
      <table><tr><th>When</th><th>Wks</th><th>BP</th><th>HR</th><th>Temp</th><th>Other</th><th>Level</th><th>Status</th></tr>
      ${d.submissions.map((s) => `<tr><td class="small">${fmtTime(s.created_at)}</td><td class="num">${s.gestational_weeks ?? ""}</td>
        <td class="num">${s.systolic ? `${s.systolic}/${s.diastolic}` : "—"}</td><td class="num">${s.heart_rate ?? ""}</td><td class="num">${s.temperature ?? ""}</td>
        <td class="small">${esc([s.glucose ? `glucose ${s.glucose}` : "", s.fetal_movement && s.fetal_movement !== "normal" ? `movements ${pretty(s.fetal_movement)}` : "", ...(s.symptoms || []).map(symptomLabel)].filter(Boolean).join(", "))}</td>
        <td>${badge(s.final_level)}</td><td class="small muted">${esc(pretty(s.status))}</td></tr>`).join("")}</table></div></div>`);
}

/* ------------------------------------------------------------------ Alerts */
const ALERT_ICON = { missed_checkin: "calendar", bp_trend: "chart", urgent_review: "alert", review_overdue: "clock", escalated: "arrowup", due_soon: "baby" };
function alertsTable(alerts, compact = false) {
  if (!alerts.length) return empty("check", "No open alerts");
  return `<div class="table-wrap"><table>
    ${alerts.map((a) => `<tr>${compact ? "" : `<td class="click" onclick="showPatient('${esc(a.patient_id)}')">${person(a.name, esc(a.patient_id))}</td>`}
      <td><div class="row" style="flex-wrap:nowrap;align-items:flex-start"><span class="kpi-icon" style="width:30px;height:30px;border-radius:8px">${I(ALERT_ICON[a.kind] || "bell", "sm")}</span>
        <div><b>${esc(ALERT_LABEL[a.kind] || cap(pretty(a.kind)))}</b> ${badge(a.severity)}<div class="small muted">${esc(a.detail)}</div></div></div></td>
      <td class="small muted" style="white-space:nowrap">${ago(a.created_at)}</td>
      <td style="text-align:right">${a.acknowledged ? `<span class="small muted">${I("check", "sm")} done</span>` : `<button class="ghost" onclick="ackAlert(${a.id})" title="Acknowledge">${I("check")} Done</button>`}</td></tr>`).join("")}</table></div>`;
}
async function ackAlert(id) {
  try { await api(`/api/alerts/${id}/ack`, { method: "POST" }); toast("Alert acknowledged"); route(); }
  catch (e) { toast("Error: " + e.message); }
}
async function viewAlerts() {
  const alerts = await api("/api/alerts"); refreshChrome();
  app.innerHTML = `${head("bell", "Alerts", "Raised by the monitoring scan (n8n runs it every 6 hours) and by escalations.",
      `<button class="primary" onclick="runScan()">${I("refresh")} Run scan now</button>`)}
    <div class="card">${alertsTable(alerts)}</div>`;
}
async function runScan() {
  try {
    const r = await api("/api/monitoring/scan", { method: "POST" });
    toast(`Scan complete: ${r.new_alerts ? r.new_alerts.length : r.new_alert_count} new alert(s)`); route();
  } catch (e) { toast("Error: " + e.message); }
}

/* ------------------------------------------------------------------ Check-in form (patient + nurse) */
const FM_OPTIONS = [["normal", "Normal"], ["reduced", "Less than usual"], ["absent", "Not felt today"], ["not_yet_felt", "Not felt yet (early pregnancy)"]];
function checkinFormHtml() {
  const nurse = ROLE === "nurse";
  return `
    <div class="demo">${I("sparkle", "sm")} Demo fill:
      <button onclick="preset('normal')">Normal</button><button onclick="preset('bp')">Raised BP</button>
      <button onclick="preset('pe')">Severe BP + headache</button><button onclick="preset('fm')">Reduced movement</button></div>
    <div class="step"><div class="step-n">${I("gauge")}</div><div>
      <h3>Blood pressure</h3><p class="muted">${nurse ? "Seated reading." : "Sit quietly for 5 minutes, then measure."}</p>
      <div class="bp-inputs"><input id="f-systolic" type="number" inputmode="numeric" placeholder="120" aria-label="Systolic"><span class="slash">/</span>
        <input id="f-diastolic" type="number" inputmode="numeric" placeholder="80" aria-label="Diastolic"><span class="unit">mmHg</span></div></div></div>
    <div class="step"><div class="step-n">${I("baby")}</div><div>
      <h3>Baby's movements</h3><p class="muted">Compared with what is usual for your baby.</p>
      <input type="hidden" id="f-fetal_movement">
      <div class="seg" id="fm-seg">${FM_OPTIONS.map(([v, l]) => `<button type="button" data-v="${v}" onclick="setFM('${v}')">${l}</button>`).join("")}</div></div></div>
    <div class="step"><div class="step-n">${I("heart")}</div><div>
      <h3>${nurse ? "Symptoms reported" : "How are you feeling?"}</h3><p class="muted">Tap any that apply.</p>
      <div class="chips">${state.meta.symptoms.map((s) => `<label class="chip"><input type="checkbox" value="${esc(s.code)}" class="sym"><span>${I("check")}${esc(s.label)}</span></label>`).join("")}</div></div></div>
    <div class="step"><div class="step-n">${I("note")}</div><div>
      <details class="more"><summary>${I("chevron", "sm")} More readings (optional): heart rate, temperature, oxygen, glucose, weight</summary>
        <div class="form-grid">
          <div><label>${I("heart", "sm")} Heart rate</label><input id="f-heart_rate" type="number" placeholder="bpm"></div>
          <div><label>${I("thermo", "sm")} Temperature</label><input id="f-temperature" type="number" step="0.1" placeholder="°C"></div>
          <div><label>${I("wind", "sm")} Oxygen (SpO₂)</label><input id="f-spo2" type="number" placeholder="%"></div>
          <div><label>${I("droplet", "sm")} Glucose</label><input id="f-glucose" type="number" placeholder="mg/dL"></div>
          <div><label>${I("scale", "sm")} Weight</label><input id="f-weight_kg" type="number" step="0.1" placeholder="kg"></div>
        </div></details>
      <div class="field section"><label>${nurse ? "Nursing notes" : "Anything else you'd like to tell us?"}</label><textarea id="f-notes" style="min-height:64px" placeholder="${nurse ? "Observations, context…" : "In your own words…"}"></textarea></div>
      <button class="primary big" id="submit-btn" onclick="submitCheckin()">${I("send")} ${nurse ? "Record & triage" : "Send check-in"}</button>
      <div id="submit-result" class="section"></div></div></div>`;
}
function setFM(v) {
  $("#f-fetal_movement").value = v || "";
  document.querySelectorAll("#fm-seg button").forEach((b) => b.classList.toggle("on", b.dataset.v === v));
}
const PRESETS = {
  normal: { systolic: 114, diastolic: 72, heart_rate: 82, temperature: 36.7, spo2: 98, fetal_movement: "normal", symptoms: ["heartburn"] },
  bp: { systolic: 146, diastolic: 93, heart_rate: 88, temperature: 36.8, spo2: 98, fetal_movement: "normal", symptoms: ["swelling_feet"] },
  pe: { systolic: 166, diastolic: 112, heart_rate: 96, temperature: 36.9, spo2: 97, fetal_movement: "normal", symptoms: ["severe_headache", "visual_disturbance"], notes: "Headache since this morning that won't go away." },
  fm: { systolic: 118, diastolic: 74, heart_rate: 84, temperature: 36.7, spo2: 98, fetal_movement: "reduced", symptoms: [], notes: "Baby much quieter than usual since yesterday." },
};
function preset(name) {
  const p = PRESETS[name];
  ["systolic", "diastolic", "heart_rate", "temperature", "spo2", "glucose", "weight_kg", "notes"].forEach((k) => ($("#f-" + k).value = p[k] ?? ""));
  setFM(p.fetal_movement);
  document.querySelectorAll(".sym").forEach((c) => (c.checked = p.symptoms.includes(c.value)));
}
async function submitCheckin() {
  const body = { symptoms: [...document.querySelectorAll(".sym:checked")].map((c) => c.value) };
  if (ROLE === "nurse") body.patient_id = state.nursePatient;
  for (const k of ["systolic", "diastolic", "heart_rate", "spo2", "glucose"]) { const v = $("#f-" + k).value; if (v) body[k] = parseInt(v, 10); }
  for (const k of ["temperature", "weight_kg"]) { const v = $("#f-" + k).value; if (v) body[k] = parseFloat(v); }
  if ($("#f-fetal_movement").value) body.fetal_movement = $("#f-fetal_movement").value;
  if ($("#f-notes").value.trim()) body.notes = $("#f-notes").value.trim();
  const out = $("#submit-result"); const btn = $("#submit-btn"); btn.disabled = true;
  out.innerHTML = `<div class="notice"><span class="spinner"></span><div>${ROLE === "patient" ? "Sending to your care team…" : "Running safety rules → guideline search → AI agent → routing…"}</div></div>`;
  try {
    const { submission_id } = await api("/api/submissions", { method: "POST", body: JSON.stringify(body) });
    let d;
    for (let i = 0; i < 150; i++) {  // n8n may take up to 120 s before the local fallback finishes
      d = await api(`/api/submissions/${submission_id}`);
      if (!["received", "processing"].includes(d.submission.status)) break;
      await new Promise((r) => setTimeout(r, 1000));
    }
    const s = d.submission;
    if (ROLE === "patient") {
      out.innerHTML = s.status === "error" ? `<div class="notice warn">${I("alert")}<div>We couldn't process this automatically. Your care team has been notified.</div></div>`
        : s.route === "chatbot" ? `<div class="notice ok">${I("check")}<div><b>Thank you.</b> Your readings look reassuring. See the reply in your messages.</div></div>`
        : `<div class="notice warn">${I("steth")}<div><b>Received.</b> A doctor is reviewing your check-in. Please read the message in your inbox now.</div></div>`;
      loadChat();
    } else {
      const a = d.assessment;
      out.innerHTML = s.status === "error" ? `<div class="notice err">${I("alert")}<div>Processing failed. See the audit log.</div></div>` : `
        <div class="notice ${s.route === "chatbot" ? "ok" : "warn"}">${I(s.route === "chatbot" ? "sparkle" : "inbox")}<div>
          <div class="row">${badge(s.final_level)} <b>${s.route === "chatbot" ? "AI chatbot replied to the patient" : "Sent for physician review"}</b></div>
          <div class="small muted">${esc(s.orchestrator)} · ${esc(a?.engine || "")}${s.route !== "chatbot" ? ` · review #${d.review?.id} (${esc(d.review?.priority)}) · <a href="#reviews/${d.review?.id}">view</a>` : ""}</div></div></div>`;
      refreshChrome();
    }
    if (s.status !== "error") resetForm();
  } catch (e) { out.innerHTML = `<div class="notice err">${I("alert")}<div>${esc(e.message)}</div></div>`; }
  btn.disabled = false;
}
function resetForm() {
  ["systolic", "diastolic", "heart_rate", "temperature", "spo2", "glucose", "weight_kg", "notes"].forEach((k) => ($("#f-" + k).value = ""));
  setFM(""); document.querySelectorAll(".sym").forEach((c) => (c.checked = false));
}

/* ------------------------------------------------------------------ Patient portal */
function emergencyInfo() {
  openDrawer(`${head("phone", "Emergency", "Don't wait for a message reply.")}
    <div class="card" style="max-width:560px"><div class="notice err" style="margin-bottom:14px">${I("phone")}<div><b>Call 108</b> (or your local emergency number) or go to the nearest hospital now if you have:</div></div>
    <ul class="flags">${["Heavy vaginal bleeding", "Fits / convulsions or fainting", "Severe headache with blurred vision", "Severe abdominal pain", "Fever with chills, or trouble breathing", "Waters breaking before 37 weeks", "Baby not moving"].map((t) => `<li>${I("alert", "sm")}<span>${t}</span></li>`).join("")}</ul></div>`);
}
async function viewPatientHome() {
  const d = await api("/api/me/record");
  const p = d.patient; const wk = p.gestational_weeks || 0;
  const last = d.readings[0];
  app.innerHTML = `
    ${head("heart", `Hello, ${esc(p.name.split(" ")[0])}`, `Week ${Math.floor(wk)} of 40 · due ${esc(p.edd)}`)}
    <div class="card" style="margin-bottom:16px"><div class="row small muted" style="margin-bottom:8px">${I("baby", "sm")} Your pregnancy<span class="spacer"></span>${Math.max(0, 40 - Math.floor(wk))} weeks to go</div>
      <div class="progress"><span style="width:${Math.min(100, (wk / 40) * 100)}%"></span></div></div>
    <div class="quick">
      ${qa("send", "Daily check-in", last ? "Last sent " + ago(last.created_at) : "Not sent yet", "document.getElementById('f-systolic').focus()")}
      ${qa("chat", "Ask a question", "AI assistant using WHO & NHM guidance", "document.getElementById('chat-in').focus()")}
      ${qa("chart", "My readings", "Blood pressure trend & history", "location.hash='#readings'")}
      ${qa("phone", "Emergency", "Warning signs: call 108", "emergencyInfo()", "danger")}
    </div>
    <div class="grid two">
      <div class="card">${cardHead("send", "Daily check-in")}${checkinFormHtml()}</div>
      <div class="card">
        ${cardHead("chat", "Messages")}
        <p class="small muted" style="margin-bottom:10px">Warning signs you type here go straight to a doctor.</p>
        <div class="chat" id="chat"></div>
        <div class="composer"><input id="chat-in" placeholder="Ask anything about your pregnancy…" aria-label="Message"><button class="primary" onclick="sendChat()">${I("send")} Send</button></div>
        <div class="suggest">${["What helps with heartburn?", "Can I take iron tablets with tea?", "How many check-ups should I have?"].map((q) => `<button onclick="askSuggested(this)">${esc(q)}</button>`).join("")}</div>
      </div>
    </div>`;
  $("#chat-in").onkeydown = (e) => { if (e.key === "Enter") sendChat(); };
  renderChat(d.messages);
}
function askSuggested(btn) { $("#chat-in").value = btn.textContent; sendChat(); }
function renderChat(msgs) { const el = $("#chat"); if (!el) return; el.innerHTML = messagesHtml(msgs); el.scrollTop = el.scrollHeight; }
async function loadChat() { renderChat((await api("/api/me/record")).messages); }
async function sendChat() {
  const input = $("#chat-in"); const message = input.value.trim(); if (!message) return;
  input.value = ""; const el = $("#chat");
  el.querySelector(".empty")?.remove();
  el.insertAdjacentHTML("beforeend", `<div class="msg patient"><div class="bubble">${esc(message)}</div></div>
    <div class="msg ai"><div class="who-icon">${I("sparkle")}</div><div class="bubble"><span class="typing"><i></i><i></i><i></i></span></div></div>`);
  el.scrollTop = el.scrollHeight;
  try {
    const r = await api("/api/chat", { method: "POST", body: JSON.stringify({ message }) });
    if (r.escalated) toast("Sent to a doctor urgently");
  } catch (e) { toast("Error: " + e.message); }
  loadChat();
}
async function viewMyReadings() {
  const d = await api("/api/me/record");
  const STATUS = { auto_responded: ["sparkle", "Answered"], pending_review: ["clock", "With doctor"], resolved: ["check", "Doctor replied"], historical: ["check", "Recorded"] };
  app.innerHTML = `${head("chart", "My readings", `${d.readings.length} check-ins`, `<button class="primary" onclick="location.hash='#home'">${I("plus")} New check-in</button>`)}
    <div class="card">${cardHead("gauge", "Blood pressure")}${bpChart(d.readings)}</div>
    <div class="card mt">${cardHead("list", "History")}${d.readings.length ? `<div class="table-wrap">
      <table><tr><th>When</th><th>Week</th><th>BP</th><th>Heart rate</th><th>Notes</th><th>Status</th></tr>
      ${d.readings.map((s) => { const [ic, lab] = STATUS[s.status] || ["clock", pretty(s.status)]; return `<tr><td class="small">${fmtTime(s.created_at)}</td><td class="num">${s.gestational_weeks ?? ""}</td>
        <td class="num"><b>${s.systolic ? `${s.systolic}/${s.diastolic}` : "—"}</b></td><td class="num">${s.heart_rate ?? ""}</td>
        <td class="small">${esc([s.glucose ? `glucose ${s.glucose}` : "", s.fetal_movement && s.fetal_movement !== "normal" ? `movements ${pretty(s.fetal_movement)}` : "", ...(s.symptoms || []).map(symptomLabel)].filter(Boolean).join(", "))}</td>
        <td class="small muted">${I(ic, "sm")} ${esc(lab)}</td></tr>`; }).join("")}</table></div>` : empty("chart", "No check-ins yet")}</div>`;
}

/* ------------------------------------------------------------------ Nurse portal */
async function viewNurseHome() {
  const [s, alerts, patients, reviews] = await Promise.all([refreshChrome(), api("/api/alerts"), api("/api/patients"), api("/api/reviews")]);
  const missed = alerts.filter((a) => a.kind === "missed_checkin").length;
  const overdue = reviews.filter((r) => r.due_at && new Date(r.due_at) < new Date());
  app.innerHTML = `
    ${head("clipboard", "Today's worklist", `${s.open_alerts} open alert${s.open_alerts === 1 ? "" : "s"} · ${overdue.length} review${overdue.length === 1 ? "" : "s"} past due`)}
    <div class="quick">
      ${qa("steth", "Record vitals", "Clinic visit or phone follow-up", "location.hash='#vitals'")}
      ${qa("refresh", "Run monitoring scan", "Find missed check-ins & rising BP", "runScan()")}
      ${qa("users", "Patient list", `${s.patients} active patients`, "location.hash='#patients'")}
      ${qa("inbox", "Review status", `${s.pending_reviews} waiting for a doctor`, "location.hash='#reviews'")}
    </div>
    <div class="grid kpis">
      ${kpi("bell", "Open alerts", s.open_alerts, { tone: s.open_alerts ? "alert" : "good", href: "#alerts" })}
      ${kpi("calendar", "Missed check-ins", missed, { href: "#alerts" })}
      ${kpi("clock", "Reviews past due", overdue.length, { tone: overdue.length ? "alert" : "good", href: "#reviews", sub: overdue.length ? "Chase the doctor" : "" })}
      ${kpi("users", "Patients", s.patients, { tone: "accent", href: "#patients" })}
    </div>
    <div class="grid wide-left mt">
      <div class="card">${cardHead("bell", "Alerts to action", `<a href="#alerts">All ${I("chevron", "sm")}</a>`)}${alertsTable(alerts.slice(0, 6))}</div>
      <div class="card">${cardHead("users", "Patients by risk", `<a href="#patients">All ${I("chevron", "sm")}</a>`)}
        <table>${patients.slice(0, 8).map((p) => `<tr class="click" onclick="showPatient('${esc(p.id)}')"><td>${person(p.name, `${p.gestational_weeks} wks · BP ${p.last_sbp ? `${p.last_sbp}/${p.last_dbp}` : "—"}`)}</td>
          <td>${badge(p.last_level)}</td><td style="text-align:right"><button class="ghost icon-only" title="Record vitals" onclick="event.stopPropagation();location.hash='#vitals/${esc(p.id)}'">${I("steth")}</button></td></tr>`).join("")}</table></div>
    </div>`;
}
async function viewVitals(pid) {
  const patients = await api("/api/patients");
  state.nursePatient = pid || state.nursePatient || patients[0]?.id;
  app.innerHTML = `
    ${head("steth", "Record vitals", "Runs the same AI triage and n8n workflow as a patient check-in, logged under your name.",
      `<label for="np" style="margin:0">${I("user", "sm")} Patient</label><select id="np">${patients.map((p) => `<option value="${esc(p.id)}" ${p.id === state.nursePatient ? "selected" : ""}>${esc(p.name)} · ${esc(p.id)} · ${p.gestational_weeks} wks</option>`).join("")}</select>`)}
    <div class="card" style="max-width:880px">${checkinFormHtml()}</div>`;
  $("#np").onchange = (e) => (state.nursePatient = e.target.value);
}

/* ------------------------------------------------------------------ Admin console */
const ROLE_ICON = { admin: "shield", doctor: "steth", nurse: "clipboard", patient: "heart" };
async function viewUsers() {
  const [users, pts] = await Promise.all([api("/api/admin/users"), api("/api/admin/patients")]);
  state.adminPatients = pts;
  const count = (r) => users.filter((u) => u.role === r && u.active).length;
  app.innerHTML = `
    ${head("users", "User accounts", `${users.length} accounts · ${users.filter((u) => !u.active).length} disabled`, `<button class="primary" onclick="newUserForm()">${I("userplus")} New user</button>`)}
    <div class="grid kpis" style="margin-bottom:16px">${["doctor", "nurse", "patient", "admin"].map((r) => kpi(ROLE_ICON[r], `Active ${r}s`, count(r), { tone: "accent" })).join("")}</div>
    <div class="card"><div class="table-wrap"><table><tr><th>User</th><th>Role</th><th>Linked patient</th><th>Last sign-in</th><th>Status</th><th></th></tr>
    ${users.map((u) => `<tr><td>${person(u.display_name, esc(u.username))}</td>
      <td><span class="badge">${I(ROLE_ICON[u.role], "sm")} ${esc(u.role)}</span></td>
      <td class="small">${esc(u.patient_id || "—")}</td><td class="small muted">${u.last_login ? ago(u.last_login) : "never"}</td>
      <td><span class="status-chip ${u.active ? "ok" : "bad"}"><i class="dot"></i>${u.active ? "active" : "disabled"}</span></td>
      <td style="text-align:right;white-space:nowrap"><button class="ghost" onclick="resetPw(${u.id},'${esc(u.username)}')" title="Reset password">${I("key")} Reset</button>
        ${u.id === state.me.id ? "" : `<button class="ghost" onclick="toggleUser(${u.id},${u.active ? "false" : "true"})">${I(u.active ? "power" : "check")} ${u.active ? "Disable" : "Enable"}</button>`}</td></tr>`).join("")}</table></div></div>`;
}
function showSecret(title, rows) {
  openDrawer(`${head("key", esc(title))}<div class="card" style="max-width:520px">
    <div class="notice warn" style="margin-bottom:14px">${I("lock")}<div>Copy this now. The password is shown <b>only once</b>. Share it securely and ask the user to change it after signing in.</div></div>
    <table>${rows.map(([k, v]) => `<tr><th>${esc(k)}</th><td><span class="secret">${esc(v)}</span></td></tr>`).join("")}</table></div>`);
}
function newUserForm() {
  const free = state.adminPatients.filter((p) => !p.username);
  openDrawer(`${head("userplus", "New user", "A temporary password is generated for you.")}<div class="card" style="max-width:480px">
    <div class="field"><label>Role</label><div class="seg" id="nu-role">${["doctor", "nurse", "admin", "patient"].map((r, i) => `<button type="button" data-v="${r}" class="${i ? "" : "on"}">${I(ROLE_ICON[r], "sm")} ${r}</button>`).join("")}</div></div>
    <div class="field"><label>Username (letters, numbers, . _ -)</label><input id="nu-user" placeholder="e.g. dr.rao"></div>
    <div class="field" id="nu-name-wrap"><label>Display name</label><input id="nu-name" placeholder="e.g. Dr. S. Rao"></div>
    <div class="field" id="nu-pt-wrap" hidden><label>Linked patient record</label><select id="nu-pt">${free.map((p) => `<option value="${esc(p.id)}" data-name="${esc(p.name)}">${esc(p.id)} · ${esc(p.name)}</option>`).join("") || "<option value=''>All patients already have logins</option>"}</select></div>
    <button class="primary" id="nu-go">${I("check")} Create account</button></div>`);
  let role = "doctor";
  document.querySelectorAll("#nu-role button").forEach((b) => (b.onclick = () => {
    role = b.dataset.v; document.querySelectorAll("#nu-role button").forEach((x) => x.classList.toggle("on", x === b));
    $("#nu-pt-wrap").hidden = role !== "patient"; $("#nu-name-wrap").hidden = role === "patient";
  }));
  $("#nu-go").onclick = async () => {
    const pt = $("#nu-pt").selectedOptions[0];
    try {
      const r = await api("/api/admin/users", { method: "POST", body: JSON.stringify({ role, username: $("#nu-user").value.trim(),
        display_name: role === "patient" ? pt?.dataset.name || "" : $("#nu-name").value.trim(), patient_id: role === "patient" ? pt?.value : null }) });
      showSecret("Account created", [["Username", r.username], ["Role", r.role], ["Temporary password", r.temporary_password]]); viewUsers();
    } catch (e) { toast("Error: " + e.message); }
  };
}
async function resetPw(id, username) {
  if (!confirm(`Reset the password for ${username}? They will be signed out everywhere.`)) return;
  const r = await api(`/api/admin/users/${id}/reset-password`, { method: "POST" });
  showSecret("Password reset", [["Username", username], ["Temporary password", r.temporary_password]]);
}
async function toggleUser(id, active) {
  try { await api(`/api/admin/users/${id}`, { method: "PATCH", body: JSON.stringify({ active }) }); toast(active ? "Account enabled" : "Account disabled and signed out"); viewUsers(); }
  catch (e) { toast("Error: " + e.message); }
}
async function viewRegistry() {
  const pts = await api("/api/admin/patients");
  app.innerHTML = `${head("idcard", "Patient registry", "Enrolment details only. Clinical data is visible to nurses and doctors, not administrators.",
      `<button class="primary" onclick="registerForm()">${I("plus")} Register patient</button>`)}
    <div class="card"><div class="table-wrap"><table><tr><th>Patient</th><th>Due date</th><th>Physician</th><th>Portal login</th><th>Enrolled</th></tr>
    ${pts.map((p) => `<tr><td>${person(p.name, esc(p.id))}</td><td class="small">${I("calendar", "sm")} ${esc(p.edd)}</td>
      <td class="small">${esc((p.assigned_physician || "").replace(" (synthetic)", ""))}</td>
      <td>${p.username ? `<span class="secret">${esc(p.username)}</span>` : `<span class="status-chip bad"><i class="dot"></i>none</span>`}</td><td class="small muted">${fmtTime(p.created_at)}</td></tr>`).join("")}</table></div></div>`;
}
async function registerForm() {
  const docs = (await api("/api/admin/users")).filter((u) => u.role === "doctor" && u.active);
  openDrawer(`${head("idcard", "Register patient", "Synthetic data only. Don't enter real patient information.")}<div class="card">
    <div class="form-grid" style="grid-template-columns:1fr 1fr">
      <div class="field"><label>Full name</label><input id="rp-name"></div>
      <div class="field"><label>Age</label><input id="rp-age" type="number" value="28"></div>
      <div class="field"><label>Last menstrual period</label><input id="rp-lmp" type="date"></div>
      <div class="field"><label>Phone (fake)</label><input id="rp-phone" placeholder="+91-90000-00000"></div>
      <div class="field"><label>Gravida</label><input id="rp-g" type="number" value="1"></div>
      <div class="field"><label>Parity</label><input id="rp-p" type="number" value="0"></div>
      <div class="field"><label>Baseline BP systolic</label><input id="rp-sbp" type="number" value="112"></div>
      <div class="field"><label>Baseline BP diastolic</label><input id="rp-dbp" type="number" value="72"></div>
    </div>
    <div class="field"><label>Assigned physician</label><select id="rp-doc">${docs.map((d) => `<option>${esc(d.display_name)}</option>`).join("")}</select></div>
    <div class="field"><label>Conditions</label><div class="chips">${["chronic_hypertension", "gestational_diabetes", "previous_preeclampsia", "anemia", "twin_pregnancy"].map((c) => `<label class="chip"><input type="checkbox" class="rp-c" value="${c}"><span>${I("check")}${pretty(c)}</span></label>`).join("")}</div></div>
    <label class="chip" style="display:inline-block;margin:8px 0 16px"><input type="checkbox" id="rp-login" checked><span>${I("check")}Create patient-portal login</span></label><br>
    <button class="primary" id="rp-go">${I("check")} Register</button></div>`);
  $("#rp-lmp").value = new Date(Date.now() - 20 * 7 * 864e5).toISOString().slice(0, 10);
  $("#rp-go").onclick = async () => {
    const n = (id) => ($(id).value === "" ? null : Number($(id).value));
    try {
      const r = await api("/api/admin/patients", { method: "POST", body: JSON.stringify({
        name: $("#rp-name").value.trim(), age: n("#rp-age"), lmp_date: $("#rp-lmp").value, gravida: n("#rp-g"), parity: n("#rp-p"),
        baseline_sbp: n("#rp-sbp"), baseline_dbp: n("#rp-dbp"), phone: $("#rp-phone").value || null, assigned_physician: $("#rp-doc").value,
        conditions: [...document.querySelectorAll(".rp-c:checked")].map((c) => c.value), create_login: $("#rp-login").checked }) });
      if (r.username) showSecret(`Registered ${r.patient_id}`, [["Patient ID", r.patient_id], ["Due date", r.edd], ["Username", r.username], ["Temporary password", r.temporary_password]]);
      else { closeDrawer(); toast(`Registered ${r.patient_id}`); }
      viewRegistry();
    } catch (e) { toast("Error: " + e.message); }
  };
}
async function viewSystem() {
  const s = await api("/api/admin/system");
  const chip = (ok, yes, no) => `<span class="status-chip ${ok ? "ok" : "bad"}"><i class="dot"></i>${ok ? yes : no}</span>`;
  const rowS = (ic, k, v) => `<tr><td style="width:48px"><span class="kpi-icon" style="width:32px;height:32px;border-radius:9px">${I(ic, "sm")}</span></td><td style="font-weight:600;width:220px">${k}</td><td>${v}</td></tr>`;
  app.innerHTML = `${head("server", "System status", "Health of the AI, orchestration and data services.", `<button onclick="viewSystem()">${I("refresh")} Refresh</button>`)}
    <div class="grid kpis">
      ${kpi("users", "Patients", s.patients, { tone: "accent" })}
      ${kpi("send", "Check-ins", s.submissions)}
      ${kpi("lock", "Signed-in sessions", s.active_sessions)}
    </div>
    <div class="card mt"><table>
      ${rowS("sparkle", "AI model (Gemini)", chip(s.llm, esc(s.model), "offline: rules only"))}
      ${rowS("flow", "Orchestrator", s.n8n_reachable === null ? esc(s.orchestrator) : chip(s.n8n_reachable, "n8n reachable", "n8n unreachable: local fallback"))}
      ${rowS("db", "Vector DB (Qdrant)", Object.entries(s.vector_index).map(([k, v]) => `<div class="small">${esc(k)}: <b>${v}</b> chunks</div>`).join(""))}
      ${rowS("book", "Embeddings", esc(s.embed_backend))}
      ${rowS("users", "Accounts by role", Object.entries(s.users_by_role).map(([r, n]) => `<span class="badge">${I(ROLE_ICON[r] || "user", "sm")} ${esc(r)} ${n}</span>`).join(" "))}
    </table></div>`;
}

/* ------------------------------------------------------------------ Audit */
async function viewAudit() {
  const rows = await api("/api/audit?limit=300");
  const ic = (a) => /login/.test(a) ? "lock" : /review/.test(a) ? "steth" : /notif/.test(a) ? "send" : /alert|scan/.test(a) ? "bell" : /user|password/.test(a) ? "user" : /submit/.test(a) ? "heart" : "list";
  app.innerHTML = `${head("list", "Audit log", "Every sign-in and clinical action, newest first.", `<div class="searchbox">${I("search")}<input id="aq" placeholder="Filter by actor or action"></div>`)}
    <div class="card"><div class="table-wrap"><table id="audit-t"><tr><th></th><th>Time</th><th>Actor</th><th>Action</th><th>Entity</th><th>Detail</th></tr>
    ${rows.map((r) => `<tr class="r"><td style="color:var(--faint)">${I(ic(r.action), "sm")}</td><td class="small" style="white-space:nowrap">${fmtTime(r.ts)}</td><td class="small"><span class="badge" style="text-transform:none">${esc(r.actor)}</span></td><td><b>${esc(pretty(r.action))}</b></td>
      <td class="small">${esc(r.entity)} ${esc(r.entity_id)}</td><td class="small muted">${esc(r.detail)}</td></tr>`).join("")}</table></div></div>`;
  $("#aq").oninput = (e) => { const q = e.target.value.toLowerCase(); document.querySelectorAll("#audit-t tr.r").forEach((t) => (t.hidden = !t.textContent.toLowerCase().includes(q))); };
}

/* ------------------------------------------------------------------ Router */
const PILL = (id) => `<span class="pill zero" id="${id}">0</span>`;
const NAV = {
  patient: [["home", "home", "Home", viewPatientHome], ["readings", "chart", "My readings", viewMyReadings]],
  nurse: [["home", "clipboard", "Worklist", viewNurseHome], ["vitals", "steth", "Record vitals", viewVitals], ["patients", "users", "Patients", viewPatients],
          ["alerts", "bell", "Alerts", viewAlerts, "nav-alerts"], ["reviews", "inbox", "Review status", viewReviews, "nav-reviews"]],
  doctor: [["home", "home", "Overview", viewOverview], ["reviews", "inbox", "Review queue", viewReviews, "nav-reviews"],
           ["patients", "users", "Patients", viewPatients], ["alerts", "bell", "Alerts", viewAlerts, "nav-alerts"]],
  admin: [["home", "users", "Users", viewUsers], ["registry", "idcard", "Patient registry", viewRegistry], ["system", "server", "System", viewSystem], ["audit", "list", "Audit log", viewAudit]],
};
async function route() {
  const [view, arg] = (location.hash.slice(1) || "home").split("/");
  const entry = NAV[ROLE].find(([k]) => k === view) || NAV[ROLE][0];
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === entry[0]));
  $("#crumb").innerHTML = I(entry[1]) + `<span>${entry[2]}</span>`;
  $("#sidebar").classList.remove("open");
  refreshChrome().catch(() => {});
  try {
    await entry[3](arg);
    app.classList.remove("enter"); void app.offsetWidth; app.classList.add("enter");
  } catch (e) { if (e.message !== "signed out") app.innerHTML = `<div class="card">${empty("alert", "Error: " + esc(e.message))}</div>`; }
}
window.addEventListener("hashchange", route);
document.addEventListener("keydown", (e) => {   // 1-9: jump straight to a page (quick access)
  if (e.altKey || e.ctrlKey || e.metaKey || /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName) || !$("#drawer").hidden) return;
  const n = Number(e.key); const items = NAV[ROLE];
  if (n >= 1 && n <= items.length) location.hash = "#" + items[n - 1][0];
});
(async () => {
  hydrateIcons();
  [state.me, state.meta] = await Promise.all([api("/api/auth/me"), api("/api/meta")]);
  if (state.me.role !== ROLE) { location.href = "/" + state.me.role; return; }
  $("#nav").innerHTML = NAV[ROLE].map(([k, ic, label, , pill], i) =>
    `<a href="#${k}" data-view="${k}">${I(ic)}<span class="label">${label}</span>${pill ? PILL(pill) : ""}<kbd>${i + 1}</kbd></a>`).join("");
  $(".hint").innerHTML = `${I("info", "sm")} Press <b>1</b>–<b>${NAV[ROLE].length}</b> to switch pages`;
  $("#avatar").textContent = initials(state.me.display_name);
  $("#who-name").textContent = state.me.display_name.replace(" (synthetic)", "");
  $("#who-role").textContent = state.me.role + (state.me.patient_id ? " · " + state.me.patient_id : "");
  $("#menu-btn").onclick = () => $("#sidebar").classList.toggle("open");
  const m = state.meta;
  if (ROLE !== "patient") $("#sys-status").innerHTML =
    `<span class="status-chip ${m.llm ? "ok" : "bad"}" title="AI model"><i class="dot"></i>${m.llm ? esc(m.model) : "AI offline"}</span>
     <span class="status-chip ok" title="Workflow orchestrator"><i class="dot"></i>${esc(m.orchestrator)}</span>`;
  route();
  setInterval(() => {
    const v = (location.hash.slice(1) || "home").split("/")[0];
    if (["doctor", "nurse"].includes(ROLE) && ["home", "reviews"].includes(v) && $("#drawer").hidden && !$("#dec-msg")) route();
  }, 20000);
})();
