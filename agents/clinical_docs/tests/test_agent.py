from sh_agents.base import AgentDeps
from sh_agents.fakes import FakeLLM, FakeToolClient
from sh_agents.models import AgentRequest

from app.agent import ClinicalDocsAgent, build_records

ENCOUNTER = {
    "id": "e1", "patient_id": "p1",
    "allergies": [{"id": "a1", "substance": "Penicillin", "reaction": "rash", "severity": "moderate"}],
    "vitals": [{"id": "v1", "bp_sys": 130, "bp_dia": 85, "pulse": 90, "temp_c": 38.2, "spo2": 97}],
    "notes": [{"id": "n1", "kind": "complaint", "current_version": 2, "text": "Cough for 5 days."}],
    "diagnoses": [{"id": "d1", "code": "J20", "description": "Acute bronchitis"}],
}
ORDERS = [{"id": "o1", "tests": ["CBC"], "status": "resulted"}]
RESULTS = [{"order_id": "o1", "test_code": "WBC", "value": 12.1, "unit": "10^9/L", "flag": "high"}]


class LLMDown:
    async def structured(self, *a, **k):
        raise RuntimeError("LLM_TIMEOUT")


def tools() -> FakeToolClient:
    return FakeToolClient({"get_encounter": ENCOUNTER, "get_orders": ORDERS, "get_results": RESULTS,
                           "save_summary_draft": lambda **a: {"id": "sum-1", "status": "draft"}})


def req(**ctx) -> AgentRequest:
    return AgentRequest(agent="clinical_docs", intent="encounter_summary", user_role="doctor",
                        context={"encounter_id": "e1", **ctx})


async def test_golden_path_pending_approval_with_sources():
    t = tools()
    llm = FakeLLM({"SummaryDraft": {"kind": "encounter", "statements": [
        {"text": "Presented with cough for 5 days.", "source_ref": "note:n1:v2"},
        {"text": "WBC elevated at 12.1.", "source_ref": "result:o1:WBC"},
        {"text": "Diagnosis recorded: acute bronchitis.", "source_ref": "diagnosis:d1"},
    ]}})
    r = await ClinicalDocsAgent().run(req(), AgentDeps(llm=llm, tools=t))
    assert [c[0] for c in t.calls] == ["get_encounter", "get_orders", "get_results", "save_summary_draft"]
    assert r.status == "pending_approval"
    assert r.approval.action_type == "approve_summary" and r.approval.required_role == "doctor"
    assert r.approval.resource_ref == "sum-1" and r.approval.patient_id == "p1"
    assert len(r.data["statements"]) == 3 and r.data["dropped_ungrounded"] == 0
    # the records passed to the LLM are keyed by source_ref
    assert "vitals:v1" in llm.calls[0]["data"]["records"]


async def test_ungrounded_statements_are_dropped():
    t = tools()
    llm = FakeLLM({"SummaryDraft": {"statements": [
        {"text": "Cough for 5 days.", "source_ref": "note:n1:v2"},
        {"text": "Patient has pneumonia.", "source_ref": "note:n99:v1"},
        {"text": "Chest X-ray clear.", "source_ref": "imaging:1"},
    ]}})
    r = await ClinicalDocsAgent().run(req(), AgentDeps(llm=llm, tools=t))
    saved = t.called("save_summary_draft")[0]["statements"]
    assert saved == [{"text": "Cough for 5 days.", "source_ref": "note:n1:v2"}]
    assert r.data["dropped_ungrounded"] == 2


async def test_llm_unavailable_uses_grounded_template():
    t = tools()
    r = await ClinicalDocsAgent().run(req(kind="discharge"), AgentDeps(llm=LLMDown(), tools=t))
    assert r.status == "pending_approval" and r.data["fallback_template"] is True
    assert r.data["kind"] == "discharge"
    records = build_records(ENCOUNTER, ORDERS, RESULTS)
    assert all(s["source_ref"] in records for s in r.data["statements"])


async def test_event_triggered_encounter_closed():
    t = tools()
    llm = FakeLLM({"SummaryDraft": {"statements": [{"text": "Cough.", "source_ref": "note:n1:v2"}]}})
    ev = {"event_id": "ev1", "event_type": "EncounterClosed", "data": {"encounter_id": "e1", "patient_id": "p1"}}
    r = await ClinicalDocsAgent().run(AgentRequest(agent="clinical_docs", event=ev), AgentDeps(llm=llm, tools=t))
    assert r.status == "pending_approval"
    assert t.called("get_encounter") == [{"encounter_id": "e1"}]


async def test_missing_encounter_id_is_validation_error_and_no_write():
    t = tools()
    r = await ClinicalDocsAgent().run(AgentRequest(agent="clinical_docs"), AgentDeps(llm=LLMDown(), tools=t))
    assert r.status == "error" and r.error_code == "VALIDATION_ERROR" and not t.calls


def test_record_refs():
    refs = set(build_records(ENCOUNTER, ORDERS, RESULTS))
    assert refs == {"allergy:a1", "vitals:v1", "note:n1:v2", "diagnosis:d1", "order:o1", "result:o1:WBC"}
