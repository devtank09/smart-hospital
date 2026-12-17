# Drill Report: Drill <n>, <title>

| Field | Value |
|---|---|
| Date / environment | <yyyy-mm-dd> / `rg-smarthospital-dev` |
| Facilitator / responders | <roles, not personal contact details> |
| Fault injected | <exact command or change> |
| Fault start (UTC) | <hh:mm:ss> |

## Timeline (UTC)
| Time | Event |
|---|---|
| | Fault injected |
| | First signal visible (dashboard panel / metric) |
| | Alert fired (rule name, severity) |
| | Responder acknowledged |
| | Root cause identified |
| | Mitigation applied |
| | Service recovered (SLI back to normal) |

## Metrics
| Measure | Value | Target |
|---|---|---|
| Time to detect (fault → alert) | | ≤ 5 min |
| Time to diagnose (alert → root cause) | | |
| Time to recover (alert → recovered) | | |
| Events lost | | 0 |

## Signals observed
- Alerts: <rule names; did the expected alerts fire? any noise?>
- Dashboards: <workbook + panel; attach screenshots in `drill-<n>-assets/`>
- Queries used: <monitoring/queries/…>
- Trace / correlation id examined: <id>

## Expected vs actual
| Expected signal (docs/07 §12) | Observed? | Notes |
|---|---|---|
| | | |

## Recovery verification
<how you confirmed recovery: backlog drained, SLO tiles green, no data loss>

## Gaps and follow-ups
| Gap | Action | Owner (role) | Due |
|---|---|---|---|
| | | | |
