# Remote Antenatal Monitoring Program Protocol (Synthetic Program)
Topic: program protocol
Source basis: Synthetic operating protocol written for this demonstration system; structure informed by published remote blood-pressure monitoring pathways in pregnancy. Not a real institution's policy.

## Check-in schedule
Low-risk participants submit a check-in at least twice weekly. Participants with hypertension, gestational diabetes or prior pre-eclampsia submit daily. A check-in includes blood pressure, heart rate, temperature, oxygen saturation if available, glucose for participants with diabetes, weight weekly, fetal movement status after 24 weeks, symptoms and free-text notes.

## Triage levels and response times
Low risk: automated educational response from the AI assistant; no clinician action required. Medium risk: clinician review within 24 hours; the patient receives a holding message. High risk: urgent clinician review within 30 minutes; the patient is immediately told to seek emergency care if warning signs are present, and a physician contacts them.

## Human oversight
AI-generated assessments are decision support only. For medium and high risk check-ins, no clinical advice is sent until a physician approves, edits or escalates the drafted message. Physicians may change the risk level. All decisions are logged with the physician name and time. AI assessments are never allowed to lower a risk level produced by the deterministic red-flag rules.

## Missed check-ins
If a participant misses check-ins for three days, the program sends a reminder and flags the participant for nurse outreach. Participants at high risk who miss a scheduled check-in are contacted the same day.

## Escalation
When a physician escalates a case, the patient is instructed to attend the maternity assessment unit or emergency department, and the assigned obstetric team is notified. Alerts remain open until acknowledged by a clinician.
