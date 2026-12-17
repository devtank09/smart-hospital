# Post-Incident Review: <incident title>

Blameless review. Use roles, not names. Do not include patient data: refer to patients by `patient_ref` only.

| Field | Value |
|---|---|
| Incident id / date | <id> / <yyyy-mm-dd> |
| Severity | Sev <1-3> |
| Duration (impact start → resolved) | |
| Services affected | |
| User / clinical impact | <e.g. bookings failed for 12 min; 3 critical alerts delayed> |
| SLOs affected (error budget consumed) | |

## Summary
<2–4 sentences: what happened, impact, how it was resolved>

## Timeline (UTC)
| Time | Event | Source (alert / dashboard / person) |
|---|---|---|
| | Trigger | |
| | Detection | |
| | Escalation | |
| | Mitigation | |
| | Resolution | |

## Root cause
<technical root cause and contributing factors (5 whys)>

## Detection: what monitoring caught or missed
- Caught: <alerts and panels that worked; time to detect>
- Missed or late: <signals that should have fired; noisy alerts>
- Runbook: <was the runbook entry accurate and sufficient?>

## What went well / what did not

## Action items
| Action | Type (prevent / detect / mitigate) | Owner (role) | Due | Status |
|---|---|---|---|---|
| | | | | |

## Links
Alert rule, workbook panels, queries (`monitoring/queries/`), traces (correlation ids), PRs for the fixes.
