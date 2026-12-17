from sh_agents.base import AgentDeps
from sh_agents.fakes import FakeLLM, FakeRetriever, FakeToolClient
from sh_agents.models import AgentRequest, Citation

from app.agent import LabResultsAgent, template_explanation

RESULT = [{"order_id": "o1", "test_code": "K", "value": 6.9, "unit": "mmol/L", "flag": "critical_high"},
          {"order_id": "o1", "test_code": "NA", "value": 140, "unit": "mmol/L", "flag": "normal"}]
RANGE = {"test_code": "K", "low": 3.5, "high": 5.1, "critical_low": 2.5, "critical_high": 6.5}
CRITICAL = {"event_id": "ev-123", "event_type": "CriticalLabValueDetected",
            "data": {"alert_id": "al-1", "order_id": "o1", "patient_id": "p1", "ordering_doctor_id": "doc-1",
                     "test_code": "K", "flag": "critical_high", "value": 6.9}}
READY = {"event_id": "ev-9", "event_type": "LabResultReady",
         "data": {"order_id": "o1", "patient_id": "p1", "ordering_doctor_id": "doc-1", "abnormal": True,
                  "test_codes": ["K", "NA"]}}


class LLMDown:
    async def structured(self, *a, **k):
        raise RuntimeError("LLM_TIMEOUT")


def tools() -> FakeToolClient:
    return FakeToolClient({"notify_doctor": {"id": "n-1", "status": "sent"}, "get_result": RESULT,
                           "get_reference_range": RANGE,
                           "save_explanation_draft": lambda **a: {"id": "exp-1", "status": "draft"}})


GOOD = {"text": "Potassium helps your muscles and heart work. Your level is higher than the usual range. "
                "Your doctor will discuss this result with you.",
        "reading_level": "plain", "source_refs": ["result:o1:K", "range:K", "made-up:1"]}


async def test_critical_notifies_doctor_first_with_idempotency_key():
    t = tools()
    ret = FakeRetriever([("lab_reference", "Potassium guidance", Citation(title="Lab guide"))])
    r = await LabResultsAgent().run(AgentRequest(agent="lab_results", event=CRITICAL),
                                    AgentDeps(llm=FakeLLM({"LabExplanation": GOOD}), tools=t, retriever=ret))
    assert t.calls[0] == ("notify_doctor", {"alert_id": "al-1", "doctor_id": "doc-1",
                                             "idempotency_key": "critical:ev-123"})
    assert [c[0] for c in t.calls] == ["notify_doctor", "get_result", "get_reference_range",
                                       "save_explanation_draft"]
    assert r.status == "pending_approval" and r.data["doctor_notified"] is True
    assert r.approval.action_type == "release_lab_explanation" and r.approval.required_role == "doctor"
    assert r.approval.resource_ref == "exp-1" and r.approval.patient_id == "p1"
    assert r.data["source_refs"] == ["result:o1:K", "range:K"]  # unknown ref dropped
    assert r.citations and ret.queries[0][1] == ["lab_reference"]


async def test_critical_alert_survives_draft_failure():
    t = tools()
    t.handlers["get_result"] = lambda **a: (_ for _ in ()).throw(RuntimeError("DEP_UNAVAILABLE"))
    r = await LabResultsAgent().run(AgentRequest(agent="lab_results", event=CRITICAL),
                                    AgentDeps(llm=LLMDown(), tools=t))
    assert r.status == "ok" and r.data["doctor_notified"] is True and r.data["explanation_drafted"] is False
    assert t.called("notify_doctor")


async def test_abnormal_ready_drafts_explanation_without_alert():
    t = tools()
    r = await LabResultsAgent().run(AgentRequest(agent="lab_results", event=READY),
                                    AgentDeps(llm=FakeLLM({"LabExplanation": GOOD}), tools=t))
    assert not t.called("notify_doctor")
    assert r.status == "pending_approval" and r.data["reading_level"] == "plain"
    assert t.called("get_reference_range") == [{"test_code": "K"}]  # only abnormal tests


async def test_normal_ready_does_nothing():
    t = tools()
    ev = {**READY, "data": {**READY["data"], "abnormal": False}}
    r = await LabResultsAgent().run(AgentRequest(agent="lab_results", event=ev), AgentDeps(llm=LLMDown(), tools=t))
    assert r.status == "ok" and not t.calls


async def test_diagnostic_language_replaced_by_safe_template():
    t = tools()
    bad = {**GOOD, "text": "You have hyperkalaemia. Take 10 mg of something."}
    r = await LabResultsAgent().run(AgentRequest(agent="lab_results", event=READY),
                                    AgentDeps(llm=FakeLLM({"LabExplanation": bad}), tools=t))
    saved = t.called("save_explanation_draft")[0]["text"]
    assert "you have" not in saved.lower() and r.data["fallback_template"] is True
    assert r.status == "pending_approval"


async def test_llm_down_uses_template():
    t = tools()
    r = await LabResultsAgent().run(AgentRequest(agent="lab_results", event=READY), AgentDeps(llm=LLMDown(), tools=t))
    assert r.status == "pending_approval" and "higher than the usual range (3.5 to 5.1 mmol/L)" in r.data["text"]


def test_template():
    assert "lower than" in template_explanation([{"test_code": "HB", "flag": "low"}], {})
