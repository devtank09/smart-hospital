from sh_agents.base import AgentDeps
from sh_agents.fakes import FakeLLM, FakeRetriever, FakeToolClient
from sh_agents.models import AgentRequest, Citation

from app.agent import ConciergeAgent, ConciergeExtraction, detect_department, rule_extract

TODAY = "2026-12-17"
SLOTS = [
    {"slot_start": "2026-12-18T09:00:00Z", "doctor_id": "d1", "doctor_name": "Dr A"},
    {"slot_start": "2026-12-18T10:30:00Z", "doctor_id": "d2", "doctor_name": "Dr B"},
    {"slot_start": "2026-12-18T11:00:00Z", "doctor_id": "d3"},
]


class LLMDown:
    async def structured(self, *a, **k):
        raise RuntimeError("LLM_TIMEOUT")

    async def text(self, *a, **k):
        raise RuntimeError("LLM_TIMEOUT")


def tools() -> FakeToolClient:
    return FakeToolClient({
        "search_slots": SLOTS,
        "book_appointment": lambda **a: {"id": "appt-1", "status": "booked", **a},
        "reschedule": lambda **a: {"id": a["appointment_id"], "status": "booked"},
        "cancel": lambda **a: {"id": a["appointment_id"], "status": "cancelled"},
        "list_my_appointments": [{"id": "appt-9", "status": "booked", "slot_start": "2026-12-20T09:00:00Z",
                                  "department_code": "DERM"}],
    })


def req(message: str, state: dict | None = None) -> AgentRequest:
    return AgentRequest(agent="concierge", message=message, user_role="patient", patient_id="p1",
                        context={"today": TODAY}, state=state or {})


async def test_golden_path_propose_then_book_after_confirmation():
    t = tools()
    llm = FakeLLM({"ConciergeExtraction": ConciergeExtraction(intent="book", department_code="DERM",
                                                              date="2026-12-18", part_of_day="morning")})
    agent = ConciergeAgent()
    r1 = await agent.run(req("I need a skin doctor tomorrow morning"), AgentDeps(llm=llm, tools=t))
    assert r1.status == "needs_confirmation"
    assert [c[0] for c in t.calls] == ["search_slots"]
    assert t.calls[0][1] == {"department": "DERM", "date": "2026-12-18", "part_of_day": "morning"}
    assert len(r1.state["proposed_slots"]) == 2 and r1.data["needs_confirmation"] is True
    assert not t.called("book_appointment")

    r2 = await agent.run(req("yes, book the second one", state=r1.state), AgentDeps(llm=llm, tools=t))
    assert r2.status == "ok"
    booked = t.called("book_appointment")
    assert booked == [{"slot_start": "2026-12-18T10:30:00Z", "doctor_id": "d2", "patient_id": "p1",
                       "confirmed": True}]
    assert r2.data["booked_appointment"]["id"] == "appt-1"
    assert r2.ai_generated is True


async def test_never_books_without_prior_proposal():
    t = tools()
    llm = FakeLLM({"ConciergeExtraction": ConciergeExtraction(intent="book", department_code="DERM",
                                                              date="2026-12-18")})
    r = await ConciergeAgent().run(req("Yes book a dermatology appointment tomorrow, confirm it"),
                                   AgentDeps(llm=llm, tools=t))
    assert r.status == "needs_confirmation"
    assert not t.called("book_appointment")


async def test_decline_and_unproposed_time_do_not_book():
    t = tools()
    state = {"action": "book", "proposed_slots": [
        {"slot_start": s["slot_start"], "doctor_id": s["doctor_id"]} for s in SLOTS[:2]]}
    r = await ConciergeAgent().run(req("no, neither works", state), AgentDeps(llm=LLMDown(), tools=t))
    assert r.status == "ok" and not t.called("book_appointment")
    r = await ConciergeAgent().run(req("book the 15:00 one", state), AgentDeps(llm=LLMDown(), tools=t))
    assert r.status == "needs_confirmation" and not t.called("book_appointment")
    r = await ConciergeAgent().run(req("book the 10:30 one", state), AgentDeps(llm=LLMDown(), tools=t))
    assert t.called("book_appointment")[0]["slot_start"] == "2026-12-18T10:30:00Z"


async def test_rule_based_fallback_when_llm_unavailable():
    t = tools()
    r = await ConciergeAgent().run(req("I need a skin doctor tomorrow morning"), AgentDeps(llm=LLMDown(), tools=t))
    assert r.status == "needs_confirmation"
    assert t.called("search_slots") == [{"department": "DERM", "date": "2026-12-18", "part_of_day": "morning"}]


async def test_form_flow_asks_for_missing_date_and_keeps_draft():
    t = tools()
    r1 = await ConciergeAgent().run(req("I want to see a heart doctor"), AgentDeps(llm=LLMDown(), tools=t))
    assert r1.status == "ok" and "day" in r1.reply.lower()
    assert r1.state["draft"]["department_code"] == "CARD" and not t.calls
    r2 = await ConciergeAgent().run(req("tomorrow", r1.state), AgentDeps(llm=LLMDown(), tools=t))
    assert r2.status == "needs_confirmation"
    assert t.called("search_slots")[0]["department"] == "CARD"


async def test_faq_uses_public_rag_with_citations():
    cit = Citation(title="Visiting hours", source_uri="kb/visiting.md", section="Wards")
    ret = FakeRetriever([("faq", "Visiting hours are 10:00-20:00.", cit),
                         ("triage_protocol", "staff only", Citation(title="x"))])
    llm = FakeLLM({"ConciergeExtraction": ConciergeExtraction(intent="faq")},
                  text_response="Visiting hours are 10:00 to 20:00.")
    r = await ConciergeAgent().run(req("What are the visiting hours?"),
                                   AgentDeps(llm=llm, tools=tools(), retriever=ret))
    assert r.citations == [cit]
    assert ret.queries[0][1] == ["faq", "policy"]


async def test_cancel_requires_confirmation():
    t = tools()
    r1 = await ConciergeAgent().run(req("please cancel my appointment"), AgentDeps(llm=LLMDown(), tools=t))
    assert r1.status == "needs_confirmation" and not t.called("cancel")
    r2 = await ConciergeAgent().run(req("yes", r1.state), AgentDeps(llm=LLMDown(), tools=t))
    assert t.called("cancel") == [{"appointment_id": "appt-9", "confirmed": True}]
    assert r2.status == "ok"


def test_synonyms_and_dates():
    assert detect_department("I need a skin doctor") == "DERM"
    assert detect_department("my kid has an ear ache") in {"PED", "ENT"}
    e = rule_extract("book ortho on Monday afternoon", __import__("datetime").date(2026, 12, 17))
    assert (e.intent, e.department_code, e.date, e.part_of_day) == ("book", "ORTH", "2026-12-21", "afternoon")
