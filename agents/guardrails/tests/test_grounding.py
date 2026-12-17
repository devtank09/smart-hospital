"""Grounding checks (docs/05 §6.1)."""

from sh_guardrails import grounding


def test_check_statements():
    records = {"note:1": {}, "lab:2": {}}
    st = [{"text": "BP stable", "source_ref": "note:1"}, {"text": "HB low", "source_ref": "lab:9"},
          {"text": "no ref", "source_ref": ""}]
    bad = grounding.check_statements(st, records)
    assert [b["text"] for b in bad] == ["HB low", "no ref"]


def test_check_figures_exact():
    invoice = {"subtotal": "120.50", "total": 126.53, "lines": [{"amount": "40.00"}]}
    figs = [{"label": "Subtotal", "invoice_field": "subtotal", "value": 120.5},
            {"label": "Total", "invoice_field": "total", "value": "126.50"},
            {"label": "Line", "invoice_field": "lines.0.amount", "value": "40"},
            {"label": "Ghost", "invoice_field": "discount", "value": 3}]
    bad = grounding.check_figures(figs, invoice)
    assert [(b["label"], b["reason"]) for b in bad] == [("Total", "mismatch"), ("Ghost", "unknown_field")]


def test_check_ops_figures():
    brief = {"sections": [{"title": "Beds", "figures": [{"label": "occ", "value": 0.8, "source": "api:/v1/occupancy"},
                                                        {"label": "x", "value": 3, "source": ""}]},
                          {"title": "Waits", "figures": [{"label": "p50", "value": 30, "source": "kql:waits"}]}]}
    figs = grounding.flatten_ops_brief(brief)
    assert [f["label"] for f in grounding.check_ops_figures(figs)] == ["x"]
    assert [f["label"] for f in grounding.check_ops_figures(figs, known_sources={"api:/v1/occupancy"})] == ["x", "p50"]
