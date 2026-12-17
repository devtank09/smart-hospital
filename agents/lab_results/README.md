# Lab Results Agent (AG-4: critical alert L3, explanation L2)

Tools: `notify_doctor`, `get_result`, `get_reference_range`, `save_explanation_draft`. RAG: `lab_reference`.

`CriticalLabValueDetected` -> `notify_doctor(alert_id, doctor_id, idempotency_key="critical:<event_id>")` FIRST,
deterministically and before any LLM call; then a patient explanation draft. `LabResultReady` with `abnormal`
-> explanation draft only (normal -> no-op). The explanation (`{text, reading_level: plain, source_refs[]}`) is
checked for diagnostic/prescriptive language and falls back to a safe template; it is saved as a draft and
returned as `pending_approval` with `ApprovalRequest(release_lab_explanation, doctor, resource_ref=<explanation
id>, patient_id)`. If drafting fails after a critical alert, the alert is still reported (`status=ok`).

## Run
- Tests (offline, fakes only): `cd agents/lab_results && uv run --all-packages pytest -q`
- Local server: `uvicorn app.main:create_app --factory --port 8000` (A2A host from `sh_agents.a2a`)
- Image: `docker build -f agents/lab_results/Dockerfile .` (build context = repo root)

All responses carry `ai_generated: true` and the standard disclaimer; input/output guardrails and the tool
allow-list are applied by `BaseAgent.run` (docs/05 §6-7). No PHI is logged.
