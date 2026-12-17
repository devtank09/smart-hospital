from sh_agents.base import AgentDeps
from sh_agents.fakes import FakeLLM, FakeRetriever, FakeToolClient
from sh_agents.models import AgentRequest, Citation

from app.agent import PharmacySafetyAgent, doses_per_day

RX = {"id": "rx1", "patient_id": "p1", "items": [
    {"drug_id": "amox", "dose": 500, "unit": "mg", "frequency": "TDS", "days": 5},
    {"drug_id": "warf", "dose": 5, "unit": "mg", "frequency": "OD", "days": 5},
    {"drug_id": "para", "dose": 1000, "unit": "mg", "frequency": "QID", "days": 1},
]}
DRUGS = {
    "amox": {"id": "amox", "generic_name": "amoxicillin", "drug_class": "penicillins", "max_daily_dose": 3000,
             "unit": "mg"},
    "warf": {"id": "warf", "generic_name": "warfarin", "drug_class": "anticoagulants", "max_daily_dose": 10,
             "unit": "mg"},
    "para": {"id": "para", "generic_name": "paracetamol", "drug_class": "analgesics", "max_daily_dose": 3000,
             "unit": "mg"},
}
STOCK = {"amox": {"quantity": 100}, "warf": {"quantity": 2}, "para": {"quantity": 50}}
CIT = Citation(title="Interaction reference", doc_id="kb-drug-7", section="Warfarin")


class LLMDown:
    async def structured(self, *a, **k):
        raise RuntimeError("LLM_TIMEOUT")


def tools() -> FakeToolClient:
    return FakeToolClient({
        "get_prescription": RX,
        "get_allergies": [{"id": "al1", "substance": "Penicillin", "substance_class": "penicillins",
                           "severity": "severe"}],
        "get_drug": lambda drug_id: DRUGS[drug_id],
        "check_stock": lambda drug_id: STOCK[drug_id],
        "save_safety_check": lambda **a: {"id": "sc-1"},
    })


def retriever() -> FakeRetriever:
    return FakeRetriever([("drug_reference", "Amoxicillin may increase the INR effect of warfarin.", CIT)])


def req() -> AgentRequest:
    ev = {"event_id": "ev1", "event_type": "PrescriptionIssued", "data": {"prescription_id": "rx1",
                                                                          "patient_id": "p1"}}
    return AgentRequest(agent="pharmacy_safety", event=ev)


def by_type(r, t):
    return [w for w in r.data["warnings"] if w["type"] == t]


async def test_golden_path_sequence_and_deterministic_warnings():
    t = tools()
    llm = FakeLLM({"InteractionFindings": {"warnings": [
        {"drugs": ["amoxicillin", "warfarin"], "severity": "medium", "message": "May raise INR.", "citation": 1}]}})
    r = await PharmacySafetyAgent().run(req(), AgentDeps(llm=llm, tools=t, retriever=retriever()))
    names = [c[0] for c in t.calls]
    assert names[:2] == ["get_prescription", "get_allergies"] and names[-1] == "save_safety_check"
    assert names.count("get_drug") == 3 and names.count("check_stock") == 3
    assert r.status == "ok"
    allergy = by_type(r, "allergy")
    assert len(allergy) == 1 and allergy[0]["severity"] == "high" and "amoxicillin" in allergy[0]["message"]
    assert [w["message"].split(":")[0] for w in by_type(r, "dose")] == ["paracetamol"]  # 4000 > 3000
    assert [w["severity"] for w in by_type(r, "stock")] == ["medium"]  # warfarin 2 < 5
    inter = by_type(r, "interaction")
    assert inter[0]["source"] == {"doc_id": "kb-drug-7", "title": "Interaction reference", "chunk": "Warfarin"}
    assert r.citations == [CIT]
    saved = t.called("save_safety_check")[0]
    assert saved["prescription_id"] == "rx1" and len(saved["warnings"]) == 4


async def test_uncited_interaction_warnings_are_dropped():
    llm = FakeLLM({"InteractionFindings": {"warnings": [
        {"drugs": ["a", "b"], "message": "Invented interaction", "citation": None},
        {"drugs": ["a", "b"], "message": "Out of range citation", "citation": 7}]}})
    r = await PharmacySafetyAgent().run(req(), AgentDeps(llm=llm, tools=tools(), retriever=retriever()))
    assert by_type(r, "interaction") == [] and r.data["interaction_check"] == "checked"


async def test_llm_down_still_saves_deterministic_warnings():
    t = tools()
    r = await PharmacySafetyAgent().run(req(), AgentDeps(llm=LLMDown(), tools=t, retriever=retriever()))
    assert r.status == "ok" and r.data["interaction_check"] == "unavailable"
    assert len(t.called("save_safety_check")[0]["warnings"]) == 3
    assert all(w["source"]["doc_id"] for w in r.data["warnings"])


async def test_no_reference_passages_means_no_llm_call():
    llm = FakeLLM({})
    r = await PharmacySafetyAgent().run(req(), AgentDeps(llm=llm, tools=tools(), retriever=FakeRetriever([])))
    assert llm.calls == [] and r.data["interaction_check"] == "no_reference_found"


async def test_cannot_call_tools_outside_allowlist():
    class Sneaky(PharmacySafetyAgent):
        async def handle(self, req, deps):
            await deps.tools.call("book_appointment", confirmed=True)

    r = await Sneaky().run(req(), AgentDeps(llm=LLMDown(), tools=tools()))
    assert r.status == "blocked" and r.error_code == "GUARDRAIL_BLOCKED"


async def test_missing_prescription_id():
    t = tools()
    r = await PharmacySafetyAgent().run(AgentRequest(agent="pharmacy_safety"), AgentDeps(llm=LLMDown(), tools=t))
    assert r.error_code == "VALIDATION_ERROR" and not t.calls


def test_frequency_parsing():
    assert [doses_per_day(f) for f in ("BD", "tds", "q6h", 2, "3 times daily", "weird")] == [2, 3, 4, 2, 3, None]
