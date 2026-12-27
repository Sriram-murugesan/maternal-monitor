# Karu — 60-second demo recording script

A click-by-click script for a short screen recording (LinkedIn, demos). Uses **synthetic data only**.

## Before you record (2 minutes)

1. Start Karu: `./start-local.sh` from the project root. Wait for `Sign in: http://localhost:8000/login`.
2. Open the logins: `backend/var/demo-credentials.txt`.
3. Open **two browser windows side by side** (one normal, one private/incognito — each holds one sign-in):
   - **Left window → patient** `p1005` (Bea, 31 weeks, rising BP). Stay on **Home**.
   - **Right window → doctor** `dr.osei`. Stay on **Overview**.
4. Browser zoom 90–100%, hide bookmarks bar, close other tabs. Turn on Do Not Disturb.
5. Optional: a third tab with n8n (http://localhost:5678 → *Maternal Intake & Agentic Triage* → **Executions**) to show the paused workflow.

> ⏱ The Gemini agent takes ~20–40 s to assess a case. Record continuously and **cut the wait** in editing, or add a "~30 seconds later" caption.

## The shot list

| # | Time | Window | Action | On-screen caption (optional) |
|---|---|---|---|---|
| 1 | 0–4 s | Login page | Show the Karu logo and sign-in screen. | *Karu — watching over mothers between visits* |
| 2 | 4–12 s | Left (Bea) | **Demo fill → Severe BP + headache**. Pause 1 s so viewers see 166/112, headache, blurred vision. Click **Send check-in**. | *A mother checks in from home* |
| 3 | 12–16 s | Left (Bea) | Show the holding message in Messages: care team is reviewing, emergency advice. | *No AI medical advice before a doctor reviews* |
| 4 | 16–20 s | n8n tab (optional) | Show the new execution **Waiting**. | *Workflow pauses for a human* |
| 5 | 20–34 s | Right (doctor) | Overview → urgent count went up → **Open review queue** → click Bea's case. Scroll slowly over: red flags, **rules High · AI High → final High**, key findings, **guideline evidence** (WHO/NHM titles), agent trace. | *AI assessment with real WHO & NHM sources* |
| 6 | 34–40 s | Right (doctor) | Click **Approve & send**. Toast: *n8n resumed*. | *The doctor decides* |
| 7 | 40–46 s | Left (Bea) | Bea's Messages now shows the **doctor-signed** message. | *The mother hears from her doctor* |
| 8 | 46–54 s | Left (Bea) | In chat, type `I think my water broke` → Send. Instant safety reply + toast **Sent to a doctor urgently**. | *Danger signs skip the AI and go straight to a doctor* |
| 9 | 54–60 s | Right (doctor) | Patients → click **Bea** → BP trend chart climbing past 140/160. End on the Karu logo. | *Prototype · looking for clinical partners* |

## After recording

- Reset the demo data if you want a clean second take: ask Claude to "reset Karu demo data" (restores the clean snapshot and rotates logins).
- Check the video for anything personal (browser profile name, other tabs, notifications) before posting.
