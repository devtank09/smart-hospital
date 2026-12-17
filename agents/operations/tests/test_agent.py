import asyncio

from sh_agents.base import AgentDeps
from sh_agents.fakes import FakeLLM, FakeToolClient
from sh_agents.models import AgentRequest

from app.agent import METRIC_QUERIES, OperationsAgent, aggregate, surge_warnings

OCC = {"wards": [{"ward": "A", "occupied": 45, "total": 50, "ratio": 0.9},
                 {"ward": "B", "occupied": 40, "total": 50, "ratio": 0.8}]}
WAITS = {"departments": [{"department_code": "GEN", "wait_p50_min": 52, "no_show_rate": 0.08},
                         {"department_code": "DERM", "wait_p50_min": 20, "no_show_rate": 0.12}]}
STOCK = [{"drug_id": "warf", "name": "Warfarin 5mg", "quantity": 4}]
METRIC = {"bookings_by_channel_24h": {"rows": [{"channel": "agent", "count": 41}, {"channel": "web", "count": 77}]},
          "noshow_rate_7d": {"value": 0.09}, "lab_turnaround_24h": {"value": 63}}


class LLMDown:
    async def structured(self, *a, **k):
        raise RuntimeError("LLM_TIMEOUT")


def tools(**over) -> FakeToolClient:
    h = {"get_occupancy": OCC, "get_waiting_times": WAITS, "get_stock_alerts": STOCK,
         "query_metrics": lambda query_id, timespan: METRIC[query_id]}
    h.update(over)
    return FakeToolClient(h)


def req() -> AgentRequest:
    return AgentRequest(agent="operations", intent="ops_brief", user_role="admin", context={"date": "2026-12-17"})


def all_figures(r):
    return [f for s in r.data["sections"] for f in s["figures"]]


async def test_golden_path_fanout_figures_have_sources_and_surge():
    t = tools()
    llm = FakeLLM({"OpsNarrative": {"headline": "Surge: occupancy 85% and GEN wait 52 min",
                                    "narrative": "Occupancy is 0.85 overall; ward A at 90%. 1 drug below reorder."}})
    r = await OperationsAgent().run(req(), AgentDeps(llm=llm, tools=t))
    called = sorted(c[0] for c in t.calls)
    assert called == sorted(["get_occupancy", "get_waiting_times", "get_stock_alerts"] + ["query_metrics"] * 3)
    assert {a["query_id"] for a in t.called("query_metrics")} == set(METRIC_QUERIES)
    assert t.called("get_waiting_times") == [{"date": "2026-12-17"}]
    assert r.status == "ok" and r.data["surge"] is True and r.data["fallback_template"] is False
    assert all(f["source"] for f in all_figures(r))
    assert any("wait p50" in w for w in r.data["warnings"])
    assert r.data["headline"].startswith("Surge")


async def test_tools_run_in_parallel():
    running, peak = 0, 0

    async def slow(value, **_):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.02)
        running -= 1
        return value

    t = tools(get_occupancy=lambda: slow(OCC), get_waiting_times=lambda date: slow(WAITS),
              get_stock_alerts=lambda: slow(STOCK), query_metrics=lambda query_id, timespan: slow(METRIC[query_id]))
    await OperationsAgent().run(req(), AgentDeps(llm=LLMDown(), tools=t))
    assert peak == 6


async def test_invented_numbers_in_narrative_are_rejected():
    llm = FakeLLM({"OpsNarrative": {"headline": "Occupancy 97%", "narrative": "Waits are 120 minutes."}})
    r = await OperationsAgent().run(req(), AgentDeps(llm=llm, tools=tools()))
    assert r.data["fallback_template"] is True and "97" not in r.reply and "120" not in r.reply


async def test_tolerates_individual_tool_failure():
    def boom(**_):
        raise RuntimeError("DEP_UNAVAILABLE")

    r = await OperationsAgent().run(req(), AgentDeps(llm=LLMDown(), tools=tools(get_occupancy=boom)))
    assert r.status == "ok"
    occ = r.data["sections"][0]["figures"]
    assert occ[0]["value"] is None and "unavailable" in occ[0]["source"]
    assert r.data["surge"] is True  # waits still trigger the surge rule


def test_aggregation_and_rules():
    sections, key = aggregate(OCC, WAITS, STOCK, METRIC)
    assert key == {"occupancy": 0.85, "wait_p50_max": 52, "stock_alerts": 1}
    assert [s.title for s in sections] == ["Bed occupancy", "Waiting times and no-shows", "Pharmacy stock",
                                           "Platform metrics"]
    metric_sources = {f.source for f in sections[3].figures}
    assert metric_sources == {f"query_metrics:{q}" for q in METRIC_QUERIES}
    assert surge_warnings({"occupancy": 0.85, "wait_p50_max": 45}) == []  # thresholds are strict ">"
    assert len(surge_warnings({"occupancy": 0.86})) == 1
