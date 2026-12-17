# API Management (APIM) — gateway as code

APIM (`apim-smarthosp<suffix>`, **Consumption** SKU) is deployed by `infra/bicep/modules/apim.bicep`
(called from `infra/bicep/main.bicep`). Locally, nginx plays this role (ADR-008); these policies are only
exercised in the cloud.

## Route mapping

Public path: `https://<apim>.azure-api.net/api/<prefix>/v1/...` → backend `https://<app>.<cae-default-domain>/v1/...`
(APIM strips the API path `api/<prefix>` and forwards the rest unchanged).

| Gateway prefix (`/api/<prefix>`) | APIM API name | Container app (backend) |
|---|---|---|
| `/api/identity` | `identity` | `identity-service` (incl. `/.well-known/jwks.json`) |
| `/api/patients` | `patients` | `patient-service` |
| `/api/doctors` | `doctors` | `doctor-staff-service` |
| `/api/appointments` | `appointments` | `appointment-service` |
| `/api/emr` | `emr` | `emr-service` |
| `/api/lab` | `lab` | `lab-service` |
| `/api/pharmacy` | `pharmacy` | `pharmacy-service` |
| `/api/billing` | `billing` | `billing-service` |
| `/api/beds` | `beds` | `bed-ward-service` |
| `/api/notifications` | `notifications` | `notification-service` |
| `/api/agents` | `agents` | `orchestrator` (chat, approvals; docs/05 §3.1) |

Prefixes match `web/src/api/routes.ts` and the local nginx gateway. Example:
`POST /api/appointments/v1/appointments` → `POST https://appointment-service.<domain>/v1/appointments`.
Each API has wildcard operations (`GET|POST|PUT|PATCH|DELETE /*`); subscription keys are off (auth is JWT).

## Policies

`global-policy.xml` (All APIs scope) implements docs/06 §3 and docs/07 §6:

| Concern | Policy |
|---|---|
| Correlation | `set-header x-correlation-id` when missing (`context.RequestId`), echoed on every response |
| Size limit | `Content-Length` > 6 MB → 413 `VALIDATION_ERROR` (uploads ≤ 5 MB) |
| CORS | Allows the web app origin(s) (`*` in dev; tighten to the web FQDN for prod) |
| Login throttling | `/v1/auth/login` and `/v1/auth/token`: `rate-limit-by-key` **10/min per client IP** |
| Public routes | `/.well-known/*`, `*/health`, `GET /v1/departments`: anonymous, 100/min per IP |
| JWT | `validate-jwt` (RS256) using `openid-config` = named value `jwt-openid-config-url`, issuer `jwt-issuer`, audience `jwt-audience` → 401 `AUTH_INVALID` envelope |
| User throttling | `rate-limit-by-key` **100/min per JWT `sub`** |
| Telemetry | APIM → App Insights logger (`appi-logger`), W3C correlation, **no bodies logged** |

Named values (set by Bicep): `jwt-openid-config-url` (default
`https://identity-service.<cae-domain>/.well-known/openid-configuration` — the identity service must serve an
OpenID discovery document whose `jwks_uri` points to `/.well-known/jwks.json`; override with the `jwksUrl`
parameter of `main.bicep`), `jwt-issuer` (`https://identity.smarthospital.local`), `jwt-audience` (`smart-hospital`).

## Networking: option B (budget fallback, docs/02 §6)

APIM Consumption cannot join a VNet, so APIM backends (10 services + orchestrator) use **external ingress
restricted with `ipSecurityRestrictions`** (`apps.bicep`, `exposeViaApimIpRestriction=true`,
`apimOutboundIps=[...]`). `mcp-servers` and all `agent-*` apps stay **internal**. `web` is public.
Every service validates the JWT again (defence in depth, ADR-007).

Caveat: the Consumption tier has **no dedicated static outbound IP**. Pass the regional
`AzureApiManagement.<Region>` service-tag ranges
(`az network list-service-tags -l centralindia --query "values[?name=='AzureApiManagement.CentralIndia'].properties.addressPrefixes"`)
as `apimOutboundIps`, or upgrade to Developer/Basic v2 (static IPs) or option A (Developer + VNet).
If `apimOutboundIps` is empty no IP filter is applied (JWT validation still protects every endpoint).
`internalAllowCidrs` keeps service-to-service calls inside the environment working when the filter is on.
