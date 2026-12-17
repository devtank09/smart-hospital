# Smart Hospital — Web UI (`web/`)

Minimal React 18 + Vite + TypeScript single-page app (ADR-003). It calls **only the API gateway**
(APIM in Azure, the nginx gateway locally — ADR-008). Function over polish; synthetic data only.

## Run locally

```bash
cd web
npm install
npm run dev          # http://localhost:5173 ; /api is proxied to the local gateway on http://localhost:8080
```

Start the backend first (`docker compose up` at the repo root) so the gateway answers on port 8080.
Sign in with a seeded persona account (see `data/seed_users.py`).

| Script | Purpose |
|---|---|
| `npm run dev` | Vite dev server with the `/api` proxy |
| `npm run lint` | ESLint (typescript-eslint + react-hooks), zero warnings allowed |
| `npm run typecheck` | `tsc --noEmit` (strict) |
| `npm run build` | Type check + production bundle in `dist/` |

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `VITE_API_BASE` | `/api` | Gateway base URL, baked in at build time (e.g. `https://<apim>.azure-api.net/api`) |

Gateway routes live in one file, `src/api/routes.ts`: `/api/<service-short>/v1/...` with the short names
`identity, patients, doctors, appointments, emr, lab, pharmacy, billing, beds, notifications, agents`.

## Container

```bash
docker build -t smart-hospital-web --build-arg VITE_API_BASE=https://<gateway>/api web/
docker run -p 3000:80 smart-hospital-web
```

Multi-stage build (`node:22-alpine` → `nginx:1.27-alpine`), runs as the `nginx` user, listens on 80,
SPA fallback to `index.html`, `/healthz` for probes. `/api` is **not** proxied by this nginx.
The gateway must allow CORS from the web origin when it is on a different host.

## How it works

- `src/api/client.ts` — fetch wrapper: base URL, `Authorization: Bearer` (token in `sessionStorage`),
  a new `x-correlation-id` per request, `Idempotency-Key` on creates, and parsing of the error envelope
  `{error:{code,message,correlation_id,details}}`. Errors are shown with their message, code and correlation id.
- `src/api/jwt.ts` — decodes the JWT payload (no verification; the gateway and services verify) for
  `role`, `patient_id`, `staff_id`, `exp`. The session ends automatically at `exp` (30 min, ADR-007), or on any 401.
- `src/App.tsx` — role-based screens; the navigation shows only the screens for the signed-in role.
  The services still enforce RBAC (docs/06 §2); the UI filter is convenience only.
- Every AI output (chat replies, approval drafts, pharmacy warnings, result explanations, ops brief) shows the
  **AI-generated** label and the standard disclaimer from docs/05 §6.2.

## Screens by role

| Role | Screens |
|---|---|
| patient | Book appointment, My appointments (cancel/reschedule), My bills (detail + PDF), My results (released only), Assistant chat |
| receptionist | Appointments (check-in / no-show), Register patient (consents, 409 duplicate), Search patients, Check-in / walk-in |
| nurse | Record vitals, Triage assistant, Beds & wards (admit/transfer/discharge), Approval queue |
| doctor | Encounters (allergy banner, vitals, notes + amend/history, lab orders, prescriptions, close, discharge summary), Critical alerts, Approval queue |
| lab_technician | Lab work queue + result entry (flags shown) |
| pharmacist | Verification queue (warnings + citations, approve/override/reject, dispense), Stock, Approval queue |
| billing_officer | Invoices & claims (generate, lines, pre-check, payment), Approval queue |
| admin | Operations brief, Beds & wards (occupancy), Doctors & slots, Register/Search patients, Stock |

## API assumptions not fixed in docs/03

- `GET /api/billing/v1/invoices?patient_id=&status=` — invoice list (patient "My bills", billing officer list).
- `GET /api/lab/v1/lab/results?patient_id=` — the patient's released results (also lookup by order id, documented).
- `GET /api/emr/v1/encounters/{id}` returns `allergies`, `vitals`, `notes[{id,kind,current_version,text?,versions[]}]`,
  `lab_orders`, `prescriptions` in one response.
- `GET /api/billing/v1/invoices/{id}/pdf` returns a redirect to the PDF or JSON `{url}`.
- `POST /api/agents/v1/actions/ops-brief` returns the ops-brief contract directly or under `brief`.
