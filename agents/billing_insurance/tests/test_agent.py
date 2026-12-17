from decimal import Decimal

from sh_agents.base import AgentDeps
from sh_agents.fakes import FakeLLM, FakeToolClient
from sh_agents.models import AgentRequest

from app.agent import BillingInsuranceAgent, allowed_numbers, build_figures, unsupported_numbers
from app.foundry import FoundryBillingAgent

INVOICE = {"id": "inv1", "number": "INV-2026-000123", "account_id": "acc1", "patient_id": "p1", "type": "ipd",
           "subtotal": "1500.00", "tax": "75.00", "total": "1575.00",
           "lines": [{"description": "Consultation (GEN)", "qty": 1, "unit_price": "500.00", "amount": "500.00"},
                     {"description": "Bed day (general ward)", "qty": 2, "unit_price": "500.00",
                      "amount": "1000.00"}]}
CHARGES = [{"id": "c1", "tariff_code": "CONSULT-GEN", "amount": "500.00"}]


class LLMDown:
    async def text(self, *a, **k):
        raise RuntimeError("LLM_TIMEOUT")


def tools(findings=None) -> FakeToolClient:
    return FakeToolClient({"get_invoice": INVOICE, "get_charges": CHARGES,
                           "precheck_claim": {"claim_id": "cl1", "findings": findings or []}})


def req(role="billing_officer", patient_id=None, **kw) -> AgentRequest:
    return AgentRequest(agent="billing_insurance", user_role=role, patient_id=patient_id,
                        context={"invoice_id": "inv1", **kw.pop("context", {})}, **kw)


async def test_precheck_lists_missing_items_without_approval():
    t = tools([{"code": "MISSING_INSURANCE_ID", "message": "Insurance id missing", "missing_item": "insurance_id"}])
    r = await BillingInsuranceAgent().run(req(intent="precheck", context={"submit_claim": True}),
                                          AgentDeps(llm=LLMDown(), tools=t))
    assert [c[0] for c in t.calls] == ["get_invoice", "precheck_claim"]
    assert r.status == "ok" and r.approval is None
    assert r.data["findings"][0]["missing_item"] == "insurance_id" and "insurance_id" in r.reply


async def test_clean_precheck_with_submit_needs_officer_approval():
    r = await BillingInsuranceAgent().run(req(intent="precheck", message="pre-check and submit the claim"),
                                          AgentDeps(llm=LLMDown(), tools=tools()))
    assert r.status == "pending_approval"
    assert r.approval.action_type == "submit_claim" and r.approval.required_role == "billing_officer"
    assert r.approval.resource_ref == "cl1"


async def test_explain_golden_path_numbers_match_invoice():
    t = tools()
    llm = FakeLLM(text_response="Your bill INV-2026-000123 totals 1575.00: consultation 500.00 and 2 bed days "
                                "for 1,000.00, plus tax of 75.00.")
    r = await BillingInsuranceAgent().run(req(role="patient", patient_id="p1", intent="explain"),
                                          AgentDeps(llm=llm, tools=t))
    assert [c[0] for c in t.calls] == ["get_invoice", "get_charges"]
    assert r.status == "ok" and r.data["fallback_template"] is False
    assert {f["invoice_field"]: f["value"] for f in r.data["figures"]}["total"] == "1575.00"


async def test_explain_with_invented_number_falls_back_to_exact_template():
    llm = FakeLLM(text_response="Your total is 1600.00 after a discount of 25.")
    r = await BillingInsuranceAgent().run(req(intent="explain"), AgentDeps(llm=llm, tools=tools()))
    assert r.data["fallback_template"] is True
    assert "1600" not in r.reply and "1575.00" in r.reply
    assert unsupported_numbers(r.reply, allowed_numbers(INVOICE)) == []


async def test_llm_down_uses_template():
    r = await BillingInsuranceAgent().run(req(intent="explain"), AgentDeps(llm=LLMDown(), tools=tools()))
    assert r.status == "ok" and r.data["fallback_template"] is True


async def test_patient_cannot_explain_someone_elses_invoice_or_precheck():
    t = tools()
    r = await BillingInsuranceAgent().run(req(role="patient", patient_id="p2"), AgentDeps(llm=LLMDown(), tools=t))
    assert r.status == "blocked" and not t.called("get_charges")
    r = await BillingInsuranceAgent().run(req(role="patient", patient_id="p1", intent="precheck"),
                                          AgentDeps(llm=LLMDown(), tools=t))
    assert r.status == "blocked" and not t.called("precheck_claim")


def test_figures_and_number_check():
    figs = build_figures(INVOICE)
    assert [f.invoice_field for f in figs] == ["lines[0].amount", "lines[1].amount", "subtotal", "tax", "total"]
    allowed = allowed_numbers(INVOICE)
    assert Decimal("1575") in allowed and unsupported_numbers("1,575.00 and 9.99", allowed) == ["9.99"]


class FakeRunner:
    def __init__(self, text: str) -> None:
        self.text, self.prompts = text, []

    def run(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.text


async def test_foundry_adapter_same_contract_and_grounding():
    runner = FakeRunner("Your total is 1575.00 including 75.00 tax.")
    r = await FoundryBillingAgent(runner=runner).run(req(intent="explain"), AgentDeps(llm=LLMDown(), tools=tools()))
    assert r.agent == "billing_insurance" and r.data["foundry"]["used"] is True
    assert r.reply.startswith("Your total is 1575.00") and r.data["figures"]

    bad = FoundryBillingAgent(runner=FakeRunner("Total 9999."))
    r = await bad.run(req(intent="explain"), AgentDeps(llm=LLMDown(), tools=tools()))
    assert r.data["foundry"]["used"] is False and "9999" not in r.reply
