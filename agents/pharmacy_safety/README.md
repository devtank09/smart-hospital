# Pharmacy Safety Agent (AG-5, L1)

Tools: `get_prescription`, `get_allergies`, `get_drug`, `check_stock`, `save_safety_check`. RAG: `drug_reference`.

Deterministic: allergy class match (`drug_class == substance_class` -> high), daily dose (dose x frequency) above
`max_daily_dose`, stock below the quantity needed. Interactions: retrieved passages -> LLM `InteractionFindings`;
each warning must cite a passage number, otherwise it is dropped. Warnings `{type, severity, message,
source{doc_id,title,chunk}}` are saved with `save_safety_check(prescription_id, warnings)` and returned in
`data.warnings` (`status=ok`, advisory — the pharmacist approves or overrides with a reason).

## Run
- Tests (offline, fakes only): `cd agents/pharmacy_safety && uv run --all-packages pytest -q`
- Local server: `uvicorn app.main:create_app --factory --port 8000` (A2A host from `sh_agents.a2a`)
- Image: `docker build -f agents/pharmacy_safety/Dockerfile .` (build context = repo root)

All responses carry `ai_generated: true` and the standard disclaimer; input/output guardrails and the tool
allow-list are applied by `BaseAgent.run` (docs/05 §6-7). No PHI is logged.
