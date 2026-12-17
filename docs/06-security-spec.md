# 06 — Security, Privacy and Compliance

## 1. Data classification [PDF §6.1]

| Class | Examples | Handling |
|---|---|---|
| **Restricted (PHI)** | Diagnoses, notes, lab results, prescriptions, allergies, vitals, triage notes, summaries | RBAC, encryption at rest and in transit, **audit every access**, **never in logs or metrics** |
| **Confidential (PII)** | Name, phone, address, DOB, insurance id, email | Need-to-know access; masked in the UI where possible; pseudonymised in events and telemetry |
| **Internal** | Appointment counts, stock levels, system metrics | Authenticated staff |
| **Public** | Departments, visiting hours, FAQs | Open to patients and agents |

## 2. Role-based access matrix [PDF §6.2]

R = read, W = write, O = own records only, A = approve, — = none. **Services enforce this matrix, not only the gateway.**

| Role | Patient | Appointments | EMR | Lab | Pharmacy | Billing | Beds | Telemetry |
|---|---|---|---|---|---|---|---|---|
| patient | R/W (O) | R/W (O) | R summary (O) | R released (O) | — | R (O) | — | — |
| receptionist | R/W | R/W | — | — | — | — | R | — |
| doctor | R | R | R/W/A | R, order | R, prescribe | — | R | — |
| nurse | R | R | R/W (vitals) | R | R | — | R/W | — |
| lab_technician | R minimal | — | — | R/W | — | — | — | — |
| pharmacist | R minimal | — | R prescriptions (+ allergies) | — | R/W/A | — | — | — |
| billing_officer | R minimal | R | — | — | — | R/W/A | — | — |
| admin | R | R | — | — | R | R | R/W | R aggregates |
| sre | — | — | — | — | — | — | — | R (no patient content) |
| system (agent) | Scoped by `agent` claim + the forwarded user token; see `tool_allowlist.yaml` | | | | | | | |

"R minimal" = `id, mrn, name, dob, sex` (+ insurance fields for billing_officer).
Pharmacist read of EMR allergies is an implementation clarification [DERIVED], needed for PHA-1/AG-5.

### Enforcement pattern
```python
@router.get("/v1/patients/{patient_id}")
async def get_patient(patient_id: UUID, caller: Caller = Depends(require_role("patient","receptionist","doctor","nurse","admin"))):
    caller.assert_patient_scope(patient_id)   # patient role: claim patient_id must match, else 403 + audit
    ...
    await audit(caller, "read", "patient", patient_id, purpose=caller.purpose)
```
- `require_role` validates signature, `exp`, `aud`, `iss` and the role. On failure: 401 `AUTH_INVALID` / 403 `AUTH_FORBIDDEN`, a log event `access.denied`, `sh.auth.failures{reason,service}`, and an audit row with `outcome=denied`.
- **Deny by default:** a router-level test asserts that every route declares roles (with an explicit `public` marker for open routes).
- The `X-Purpose` header (optional: `treatment`, `billing`, `operations`) is recorded in the audit. It defaults from the role.

## 3. Security controls [PDF §6.3]

| Area | Control | Implementation |
|---|---|---|
| Authentication | Short-lived signed JWT | RS256, 30 min (ADR-007); validated in APIM + every service |
| Authorisation | Role + patient scope; deny by default; 403 audited | `common.auth` |
| Network | Only the gateway (and the web app) are external; services and agents internal | Container Apps ingress; private endpoints as a stretch goal |
| Secrets | Key Vault + managed identity | Container Apps `secretref:` → Key Vault references; GitHub → Azure through **OIDC**; `.env` git-ignored; `gitleaks` in CI |
| Encryption | TLS everywhere; at rest for DB and storage (platform default) | Field-level encryption of `insurance_id` is a stretch goal |
| Audit | Append-only, who/what/when/why/where | `audit_log` per service + audit workspace (ADR-016) |
| Input safety | Validation, parameterised queries, upload checks | Pydantic models with `extra="forbid"`; SQLAlchemy only (no string SQL); uploads limited to PDF/PNG/JPG ≤ 5 MB |
| Supply chain | Pinned deps; image scan; minimal images | `uv.lock`; Trivy in CI (fail on HIGH/CRITICAL with a fix available); `python:3.11-slim`, non-root user |
| AI-specific | Guardrails, prompt and output filters, model access via MI | doc 05 §6; `Cognitive Services OpenAI User` role on the agent MIs, **no API keys** |
| Rate limiting | Gateway + per-user chat limits | APIM `rate-limit-by-key` (100 req/min per subject; 10/min on `/auth/login` per IP) |
| Privacy and retention | Synthetic data; consent stored; retention documented | §5 |

## 4. Audit requirements

- An audit row for **every read and write of restricted data**: actor id, role, action, resource, `patient_ref`, purpose, outcome, source IP, correlation id, `ai_agent` (if via an agent).
- Agent actions: audited in the orchestrator (decision and approval) **and** in the owning service (effect).
- Clinician sign-off recorded (`approved_by`, `approved_at`) on summaries, explanations, pharmacist decisions and claim submissions.
- Audit records are never deleted by application code. Retention is 1 year in the audit workspace (documented; the training environment is torn down sooner).

## 5. Privacy and retention [PDF §6.3, §7.12]

| Data | Retention (project) |
|---|---|
| Operational telemetry (App Insights / `law-smarthospital`) | 30 days |
| Audit workspace | 365 days (design value) |
| Conversations (orchestrator) | 30 days, then purged by a loop |
| Clinical data | For the lifetime of the environment (synthetic) |

**Deletion procedure (design note):** a patient deletion request → Patient service marks the record inactive and publishes `PatientErasureRequested` (future event, v2) → each service anonymises or deletes according to its legal basis. Clinical records are subject to medical-record retention law, so access is restricted instead of deleting them. Document this in the design note only. It is not implemented.

**Regulatory awareness:** the design note maps controls to DPDP Act (India) / HIPAA / GDPR concepts. **No compliance is claimed.**

## 6. Security tests (see doc 09)
Broken access control (patient A → patient B = 403 + audit), token tampering (alg=none, wrong key, expired), SQL and prompt injection,
rate limiting, telemetry PII search (T9), secrets scan.
