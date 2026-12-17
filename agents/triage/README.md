# Triage Assistant (AG-2, L1)

Tools: `get_vitals(encounter_id)`, `get_allergies(patient_id)`, `create_triage_note(...)`. RAG: `triage_protocol`.

Red flags are rules, never the model: `sh_guardrails.input_checks` runs first; the agent additionally runs a
defensive keyword + vitals rule set (SpO2 < 92, SBP < 90) and `sh_guardrails.red_flags.detect`. Any red flag ->
`status=escalated`, urgency `emergency`, department `EMER`, the LLM is not called. Output `TriageSuggestion`
`{urgency, department_code, reasons[], red_flags[], disclaimer}` — no diagnosis field exists. Red flags reported
by the model are also escalated (never hidden). LLM down -> `status=error` ("AI unavailable", manual triage).

## Run
- Tests (offline, fakes only): `cd agents/triage && uv run --all-packages pytest -q`
- Local server: `uvicorn app.main:create_app --factory --port 8000` (A2A host from `sh_agents.a2a`)
- Image: `docker build -f agents/triage/Dockerfile .` (build context = repo root)

All responses carry `ai_generated: true` and the standard disclaimer; input/output guardrails and the tool
allow-list are applied by `BaseAgent.run` (docs/05 §6-7). No PHI is logged.
