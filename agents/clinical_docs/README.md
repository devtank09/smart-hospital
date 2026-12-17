# Clinical Documentation Agent (AG-3, L2)

Tools: `get_encounter`, `get_orders`, `get_results`, `save_summary_draft`.

Records are keyed by `source_ref` (`vitals:<id>`, `note:<id>:v<ver>`, `diagnosis:<id>`, `allergy:<id>`,
`prescription:<id>`, `order:<id>`, `result:<order_id>:<test_code>`). The LLM returns `SummaryDraft
{statements[{text, source_ref}], kind}`; statements whose `source_ref` is not in the records are dropped
(`data.dropped_ungrounded`). LLM down -> a grounded deterministic template. The draft is saved as a draft and
the response is `pending_approval` with `ApprovalRequest(approve_summary, doctor, resource_ref=<summary id>)`.
Triggers: doctor request (`context.encounter_id`, `context.kind=discharge` or intent containing "discharge") or
`EncounterClosed` event.

## Run
- Tests (offline, fakes only): `cd agents/clinical_docs && uv run --all-packages pytest -q`
- Local server: `uvicorn app.main:create_app --factory --port 8000` (A2A host from `sh_agents.a2a`)
- Image: `docker build -f agents/clinical_docs/Dockerfile .` (build context = repo root)

All responses carry `ai_generated: true` and the standard disclaimer; input/output guardrails and the tool
allow-list are applied by `BaseAgent.run` (docs/05 §6-7). No PHI is logged.
