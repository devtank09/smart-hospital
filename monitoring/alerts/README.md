# Alerts

The alert rules are infrastructure as code in **[`infra/monitoring/alerts.bicep`](../../infra/monitoring/alerts.bicep)**.
They implement the 12 alerts of [docs/07 §8](../../docs/07-observability-spec.md). Every rule sends to the action group
`ag-smarthospital`, and its description links to the matching [runbook](../runbook.md) entry.

| # | Alert (docs/07 §8) | Rule name(s) | Type | Sev | Evaluation |
|---|---|---|---|---|---|
| 1 | Service down | `alert-service-down-availability`, `alert-service-down-no-healthy-replica` | Standard web test (2 locations) + metric alert; log alert | 1 | 5 min |
| 2 | High failure rate | `alert-high-failure-rate` | Log (KQL) | 2 | 15 min (5-min bins) |
| 3 | Booking latency | `alert-booking-latency` | Log | 3 | 15 min (two 5-min bins > 800 ms) |
| 4 | Dead-letter messages | `alert-dead-letter-age`, `alert-dead-letter-burst` | Metric (Service Bus) + log | 2 | 5 min / 15 min |
| 5 | Event backlog | `alert-event-backlog` | Log (custom metric) | 2 | 15 min |
| 6 | Critical lab alert late | `alert-critical-lab-alert-late` | Log (custom metric) | 1 | 5 min |
| 7 | Container instability | `alert-container-instability` | Log (RestartCount / system logs) | 2 | 15 min |
| 8 | Database pressure | `alert-database-pressure-cpu`, `alert-database-pressure-connections` | Metric (PostgreSQL) | 3 | 5 min over 10 min |
| 9 | LLM throttling | `alert-llm-throttling` | Log | 3 | 15 min |
| 10 | Guardrail spike | `alert-guardrail-spike` | Log (hourly vs 3× daily baseline) | 3 | 1 h |
| 11 | Suspicious access | `alert-suspicious-access` | Log (audit workspace) | 2 | 15 min |
| 12 | Token or cost budget | `alert-token-budget` + consumption budget in `infra/bicep/main.bicep` | Log + budget | 3 | 1 h / daily |

Cost choices: the availability test runs every 15 min (`availabilityTestFrequencySec`, default 900) from 2 locations.
Non-Sev-1 log alerts evaluate every 15 min, and only Sev 1 alerts evaluate every 5 min.

Deploy after `main.bicep` (needs the workspace, App Insights, action group, PostgreSQL and Service Bus ids):

```bash
az deployment group create -g rg-smarthospital-dev -f infra/monitoring/alerts.bicep \
  -p appInsightsId=<id> logAnalyticsId=<id> auditLogAnalyticsId=<id> actionGroupId=<id> \
     postgresServerId=<id> serviceBusNamespaceId=<id> gatewayHealthUrl=https://<apim>.azure-api.net/api/identity/health
```

Validate offline: `az bicep build --file infra/monitoring/alerts.bicep`.
