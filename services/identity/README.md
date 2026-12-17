# identity-service

Issues RS256 JWTs (30 min, `iss`/`aud` from settings) for users and machine clients (docs/03 §1, ADR-007).
Owns `users` (argon2id hashes), `service_clients`, and the append-only `access_audit` table
(`login.success`, `login.failure`, `token.issued`, `access.denied`, `user.created`). Produces/consumes no events.

| Endpoint | Roles |
|---|---|
| `GET /.well-known/jwks.json` | public |
| `GET /.well-known/openid-configuration` (issuer, `jwks_uri`, token endpoint; used by APIM `validate-jwt`) | public |
| `POST /v1/auth/login` `{username, password}` -> `{access_token, token_type, expires_in, role, ...}` | public |
| `POST /v1/auth/token` `{client_id, client_secret}` -> `role=system` token with `agent` claim | public (client creds) |
| `GET /v1/auth/me` | any authenticated |
| `GET /v1/roles` (role list + docs/06 §2 permission matrix) | admin |
| `POST /v1/users` `{username, password, role, patient_id?, staff_id?}` | admin |
| `POST /v1/audit/access-denied` | system |

Rules: lockout after 5 failed logins for 15 min; every failure increments `sh.auth.failures{reason,service}`.
Claims: `sub, role, patient_id, staff_id, agent, iss, aud, iat, exp, jti`; `kid` = RFC 7638 key thumbprint.

Config: `JWT_SIGNING_KEY_PEM` (Key Vault in cloud; when empty and `ENVIRONMENT` is `local`/`test` an ephemeral key
is generated with a warning), `PUBLIC_BASE_URL`, `TOKEN_TTL_SECONDS` (1800), `SYSTEM_CLIENTS`
(`client_id:secret:agent;...`, hashed on startup), `SEED_DEMO_USERS`, `DEMO_PASSWORD` (default `Passw0rd!` only in
local/test), `DEMO_PATIENT_ID`, `DEMO_DOCTOR_STAFF_ID`. Demo users: patient1, receptionist1, doctor1, nurse1,
labtech1, pharmacist1, billing1, admin1, sre1.

```bash
cd services/identity && python -m uv run --all-packages pytest -q   # needs test Postgres on :55432
uvicorn app.main:create_app --factory --port 8000
```
