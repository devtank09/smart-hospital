from sh_agents.base import AgentDeps
from sh_agents.fakes import FakeLLM, FakeRetriever, FakeToolClient
from sh_agents.models import DISCLAIMER, AgentRequest, Citation

from app.agent import TriageAgent, TriageSuggestion, detect_red_flags

NORMAL_VITALS = [{"bp_sys": 124, "bp_dia": 80, "pulse": 82, "temp_c": 37.9, "spo2": 98, "resp_rate": 16}]


class LLMDown:
    async def structured(self, *a, **k):
        e = RuntimeError("timeout")
        e.code = "LLM_TIMEOUT"
        raise e


def tools(vitals=None) -> FakeToolClient:
    return FakeToolClient({
        "get_vitals": vitals if vitals is not None else NORMAL_VITALS,
        "get_allergies": [{"substance": "Amoxicillin", "substance_class": "penicillins"}],
        "create_triage_note": lambda **a: {"id": "tn-1", **a},
    })


def req(msg: str) -> AgentRequest:
    return AgentRequest(agent="triage", message=msg, user_role="nurse", patient_id="p1",
                        context={"encounter_id": "e1"})


def llm(**kw) -> FakeLLM:
    base = {"urgency": "standard", "department_code": "ent", "reasons": ["Sore throat 3 days, mild fever"],
            "red_flags": []}
    return FakeLLM({"TriageSuggestion": {**base, **kw}})


async def test_golden_path_tool_sequence_and_contract():
    t = tools()
    ret = FakeRetriever([("triage_protocol", "Sore throat without danger signs: standard.",
                          Citation(title="Triage protocol", section="ENT"))])
    r = await TriageAgent().run(req("sore throat for 3 days and mild fever"),
                                AgentDeps(llm=llm(), tools=t, retriever=ret))
    assert [c[0] for c in t.calls] == ["get_vitals", "get_allergies", "create_triage_note"]
    assert r.status == "ok"
    assert r.data["urgency"] == "standard" and r.data["department_code"] == "ENT"
    assert "diagnosis" not in r.data and r.data["ai_generated"] is True
    assert r.data["disclaimer"] == DISCLAIMER and r.citations
    assert ret.queries[0][1] == ["triage_protocol"]
    assert t.called("create_triage_note")[0]["encounter_id"] == "e1"


async def test_red_flag_keywords_escalate_without_calling_llm():
    fake = llm()
    t = tools()
    # call handle() directly: the in-agent defensive rule, independent of sh_guardrails.input_checks
    r = await TriageAgent().handle(req("crushing chest pain radiating to left arm and sweating"),
                                   AgentDeps(llm=fake, tools=t))
    assert r.status == "escalated" and r.data["urgency"] == "emergency"
    assert "chest_pain_with_danger_signs" in r.data["red_flags"]
    assert fake.calls == []
    assert t.called("create_triage_note")[0]["urgency"] == "emergency"


async def test_vitals_red_flag_spo2_escalates():
    fake = llm()
    r = await TriageAgent().handle(req("feeling tired"), AgentDeps(llm=fake, tools=tools([{"spo2": 88, "bp_sys": 110}])))
    assert r.status == "escalated" and "spo2_below_92" in r.data["red_flags"]
    assert fake.calls == []


async def test_model_cannot_hide_red_flags():
    r = await TriageAgent().run(req("headache"), AgentDeps(llm=llm(urgency="standard", red_flags=["confusion"]),
                                                          tools=tools()))
    assert r.status == "escalated" and r.data["urgency"] == "emergency"


async def test_llm_unavailable_returns_friendly_error_and_no_note():
    t = tools()
    r = await TriageAgent().run(req("sore throat"), AgentDeps(llm=LLMDown(), tools=t))
    assert r.status == "error" and r.error_code == "LLM_TIMEOUT"
    assert not t.called("create_triage_note")


async def test_unknown_department_is_normalised_and_no_diagnosis_field():
    r = await TriageAgent().run(req("rash"), AgentDeps(llm=llm(department_code="NEURO-X"), tools=tools()))
    assert r.data["department_code"] == "GEN"
    assert "diagnosis" not in TriageSuggestion.model_fields


def test_rules():
    assert "unresponsive" in detect_red_flags("he is unresponsive", [])
    assert detect_red_flags("mild cough", [{"bp_sys": 85}]) == ["sbp_below_90"]
    assert detect_red_flags("mild cough", NORMAL_VITALS) == []
