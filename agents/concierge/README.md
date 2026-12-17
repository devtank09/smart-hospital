# Appointment Concierge Agent (AG-1, L3 after explicit confirmation)

Tools: `search_slots`, `book_appointment`, `reschedule`, `cancel`, `list_my_appointments` (+ allow-listed
`get_patient_contact`, `list_departments`). RAG: `faq`, `policy` (audience `public`) with citations.

Flow: LLM structured extraction (`ConciergeExtraction`) merged with a deterministic rule parser (synonym table
"skin doctor" -> DERM, relative dates) -> `search_slots` -> up to 2 slots proposed with `status=needs_confirmation`
and `state.proposed_slots`. Only when the NEXT turn carries that state and an explicit confirmation ("yes",
"book the second one", "the 10:30 one") does it call `book_appointment(confirmed=True)`. A time that was not
proposed, or a negative answer, never books. LLM down -> rule-based form flow (department -> date -> slot ->
confirm) using `state.draft`.

State contract (orchestrator must round-trip `AgentResponse.state` into the next `AgentRequest.state`):
`{action: book|reschedule, proposed_slots: [{slot_start, doctor_id, doctor_name, department_code}], appointment_id?}`,
`{pending_cancel: <appointment_id>}`, or `{draft: {intent, department_code, date, part_of_day, appointment_id}}`.
`context.today` (ISO) may override the clock; `context.patient_id` is used for receptionist bookings.

## Run
- Tests (offline, fakes only): `cd agents/concierge && uv run --all-packages pytest -q`
- Local server: `uvicorn app.main:create_app --factory --port 8000` (A2A host from `sh_agents.a2a`)
- Image: `docker build -f agents/concierge/Dockerfile .` (build context = repo root)

All responses carry `ai_generated: true` and the standard disclaimer; input/output guardrails and the tool
allow-list are applied by `BaseAgent.run` (docs/05 §6-7). No PHI is logged.
