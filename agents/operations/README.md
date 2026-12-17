# Operations Agent (AG-7, L1)

Tools: `get_occupancy`, `get_waiting_times(date)`, `get_stock_alerts`, `query_metrics(query_id, timespan)` with the
named-query allow-list `bookings_by_channel_24h`, `noshow_rate_7d`, `lab_turnaround_24h`.

Parallel fan-out (`asyncio.gather`) -> deterministic aggregation into `OpsBrief {headline, sections[{title,
figures[{label, value, source}]}], warnings[]}`; failed sources become figures with `value=null` and source
`<tool> (unavailable)`. Surge rules: occupancy > 0.85 or wait p50 > 45 min. The LLM writes headline + narrative
from the figures only; any number not present in the figures -> deterministic narrative.

## Run
- Tests (offline, fakes only): `cd agents/operations && uv run --all-packages pytest -q`
- Local server: `uvicorn app.main:create_app --factory --port 8000` (A2A host from `sh_agents.a2a`)
- Image: `docker build -f agents/operations/Dockerfile .` (build context = repo root)

All responses carry `ai_generated: true` and the standard disclaimer; input/output guardrails and the tool
allow-list are applied by `BaseAgent.run` (docs/05 §6-7). No PHI is logged.
