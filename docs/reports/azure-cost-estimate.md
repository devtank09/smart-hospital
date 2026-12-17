# Azure cost estimate (dev environment, default parameters)

Estimate for `rg-smarthospital-dev` in `centralindia` with the defaults in `infra/bicep/main.bicepparam`
and `infra/bicep/apps.bicep`. Prices are approximate pay-as-you-go list prices in USD (December 2026,
rounded) and vary by region and currency. Check them with the
[Azure pricing calculator](https://azure.microsoft.com/pricing/calculator/) before you deploy.
"Always on" means the resource runs the whole month (730 h).

| Resource | Name | SKU / setting (default) | Approx. USD / month | Notes |
|---|---|---|---|---|
| Container Apps environment | `cae-smarthospital` | Consumption workload profile | 0 | You pay only for app usage |
| Container Apps (20 apps) | `identity-service` … `web` | 0.25 vCPU / 0.5 GiB; min 1 replica for identity, appointment, doctor-staff and orchestrator, 0 for the rest; max 3 | 15 – 35 | 4 replicas that stay on, mostly billed at the idle rate. The monthly free grant (180k vCPU-s, 360k GiB-s, 2M requests) covers some of it. Scale-to-zero apps cost nothing while idle |
| PostgreSQL Flexible Server | `pg-smarthosp<sfx>` | Burstable **B1ms**, 32 GB storage, 7-day backup, no HA | 16 – 18 | About $12.5 compute + $3.7 storage. Stopping the server pauses compute billing |
| Service Bus | `sb-smarthosp<sfx>` | **Standard** (7 topics, 24 subscriptions) | ~10 | Base charge; includes 13M operations |
| Container Registry | `acrsmarthosp<sfx>` | **Basic** | ~5 | 10 GB included. `az acr build` adds about $0.0001 per build-second |
| Key Vault | `kv-smarthosp<sfx>` | Standard, RBAC | < 1 | $0.03 per 10k operations |
| Storage account | `stsmarthosp<sfx>` | Standard LRS, Hot (`invoices`, `kb-sources`) | < 1 | A few MB |
| API Management | `apim-smarthosp<sfx>` | **Consumption** | ~0 | First 1M calls a month are free, then $3.50 per million |
| Azure OpenAI | `aoai-smarthosp<sfx>` | S0; chat deployment 10K TPM + embeddings 10K TPM (Standard, pay per token) | 1 – 10 | Usage only. A small GPT-4o-mini-class model costs about $0.15 per 1M input tokens and $0.60 per 1M output tokens; `text-embedding-3-small` about $0.02 per 1M tokens. `DAILY_TOKEN_BUDGET` caps it |
| AI Search | `srch-smarthosp<sfx>` | **Free** | 0 | Free tier: 50 MB, 3 indexes, one per subscription. The `basic` option costs about **$75/month**; use it only if you must |
| Log Analytics (operational) | `law-smarthospital` | Pay-as-you-go, 30-day retention | 0 – 15 | About $2.3–2.8 per GB after the free 5 GB/month. App Insights is workspace-based and its data counts here |
| Log Analytics (audit) | `law-smarthospital-audit` | Pay-as-you-go, 30-day retention | < 2 | Low volume (audit events only) |
| Application Insights | `appi-smarthospital` | Workspace-based, **daily cap 1 GB** | (in LA) | The cap limits the worst case to about 30 GB a month (about $70); a typical dev month is 1–5 GB |
| Availability test | standard web test on the gateway `/health` | 2 locations, every 15 min | ~7 | About $0.0012 per run: 2 × 96 × 30 ≈ 5.8k runs. At a 5-minute interval it is about $21 |
| Alert rules (12) | `infra/monitoring/alerts.bicep` | Log alerts every 5–15 min, metric alerts | 5 – 10 | Log alerts cost about $0.50–1.50 per rule per month, metric alerts about $0.10 per time series |
| Workbooks (6), action group, budget | `ag-smarthospital`, `budget-smarthospital` | n/a | 0 | Email notifications are free within quota |
| Foundry project (optional) | `fdy-smarthosp` | `deployFoundry=false` | 0 | Usage-based if you turn it on |
| **Total (idle to light demo use)** | | | **≈ 60 – 110** | Most of it is fixed: PostgreSQL + Service Bus + ACR + always-on replicas + monitoring |

## Guidance to stay within the $100 budget

1. **The budget is enforced in IaC.** `budget-smarthospital` (default $100/month) emails the
   action group at **80%** and **100%** of actual spend. Change it with the `budgetAmount` parameter in `main.bicepparam`.
2. **Scale to zero when idle.** `./infra/scripts/stop-apps.sh` sets every container app to 0 replicas.
   `--include-db` also stops PostgreSQL, which then bills storage only and restarts automatically after 7 days.
   `./infra/scripts/stop-apps.sh --start` brings the apps back.
3. **Tear down after the demo.** `./infra/scripts/teardown.sh` deletes the resource group. Purge soft-deleted
   Key Vault, Cognitive Services and APIM instances if you plan to redeploy with the same names.
4. **Keep the cheap SKUs.** Keep AI Search on `free`, APIM on Consumption and PostgreSQL on B1ms. Do not
   raise model capacity (TPM) unless a load test needs it.
5. **Watch telemetry ingestion.** Ingestion is the main cost that can grow. Keep the App Insights daily cap,
   lower `OTEL_TRACES_SAMPLER_ARG` if ingestion grows, and review the "Usage and estimated costs" blade every week.
6. **Watch tokens.** Dashboard 5 shows the estimated token cost per agent per day. The *Token or cost budget*
   alert fires when daily tokens exceed `DAILY_TOKEN_BUDGET`.
