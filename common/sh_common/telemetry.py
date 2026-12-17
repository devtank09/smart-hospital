"""OpenTelemetry setup and the full custom-metric catalogue (docs/07 §3–4).

Always use these instruments; never create ad-hoc metric names.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable

from opentelemetry import metrics, trace
from opentelemetry.metrics import CallbackOptions, Observation

log = logging.getLogger(__name__)

PII_ATTR_FRAGMENTS = ("name", "phone", "email", "address", "dob", "insurance", "note", "prompt",
                      "completion", "password")
_configured = False


def _scrub(attrs: dict) -> dict:
    return {k: v for k, v in attrs.items()
            if not any(f in k.lower() for f in PII_ATTR_FRAGMENTS) and k.lower() != "value"}


def setup_telemetry(service_name: str, app=None) -> None:
    """Configure tracing/metrics/log export. Safe to call more than once."""
    global _configured
    os.environ.setdefault("OTEL_SERVICE_NAME", service_name)
    if _configured:
        if app is not None:
            _instrument_app(app)
        return
    _configured = True
    conn = os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING", "")
    otlp = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    try:
        if conn:
            from azure.monitor.opentelemetry import configure_azure_monitor

            configure_azure_monitor(
                connection_string=conn,
                logger_name="",  # export structured logs too
                instrumentation_options={"fastapi": {"enabled": True}, "httpx": {"enabled": True},
                                         "sqlalchemy": {"enabled": True}},
            )
        elif otlp:
            from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
            from opentelemetry.sdk.metrics import MeterProvider
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor

            res = Resource.create({"service.name": service_name})
            tp = TracerProvider(resource=res)
            tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp, insecure=True)))
            trace.set_tracer_provider(tp)
            reader = PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=otlp, insecure=True))
            metrics.set_meter_provider(MeterProvider(resource=res, metric_readers=[reader]))
        else:
            from opentelemetry.sdk.metrics import MeterProvider
            from opentelemetry.sdk.trace import TracerProvider

            trace.set_tracer_provider(TracerProvider())
            metrics.set_meter_provider(MeterProvider())
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor().instrument()
    except Exception:  # telemetry must never take a service down
        log.exception("telemetry.setup_failed")
    _rebind_instruments()
    if app is not None:
        _instrument_app(app)


def _instrument_app(app) -> None:
    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        if not getattr(app.state, "_otel_instrumented", False):
            FastAPIInstrumentor.instrument_app(app, excluded_urls="health,ready")
            app.state._otel_instrumented = True
    except Exception:
        log.exception("telemetry.instrument_failed")


def instrument_engine(engine) -> None:
    try:
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine, enable_commenter=False)
    except Exception:
        log.exception("telemetry.sqlalchemy_failed")


tracer = trace.get_tracer("smarthospital")


class _Metrics:
    """Lazily (re)bound instrument holder so instruments attach to the configured provider."""

    def __init__(self) -> None:
        self.bind()

    def bind(self) -> None:
        m = metrics.get_meter("smarthospital")
        self.appointments_booked = m.create_counter("sh.appointments.booked")
        self.appointments_noshow = m.create_counter("sh.appointments.noshow")
        self.opd_wait_ms = m.create_histogram("sh.opd.wait_ms", unit="ms")
        self.lab_turnaround_ms = m.create_histogram("sh.lab.turnaround_ms", unit="ms")
        self.lab_critical_alerts = m.create_counter("sh.lab.critical_alerts")
        self.prescriptions_issued = m.create_counter("sh.prescriptions.issued")
        self.pharmacy_stock_low = m.create_counter("sh.pharmacy.stock_low")
        self.invoices_generated = m.create_counter("sh.invoices.generated")
        self.events_published = m.create_counter("sh.events.published")
        self.events_consumed = m.create_counter("sh.events.consumed")
        self.events_dead_lettered = m.create_counter("sh.events.dead_lettered")
        self.events_latency_ms = m.create_histogram("sh.events.latency_ms", unit="ms")
        self.agent_runs = m.create_counter("sh.agent.runs")
        self.agent_duration_ms = m.create_histogram("sh.agent.duration_ms", unit="ms")
        self.agent_guardrail_blocks = m.create_counter("sh.agent.guardrail_blocks")
        self.agent_approvals = m.create_counter("sh.agent.approvals")
        self.agent_approval_wait_ms = m.create_histogram("sh.agent.approval_wait_ms", unit="ms")
        self.llm_tokens = m.create_counter("sh.llm.tokens")
        self.llm_errors = m.create_counter("sh.llm.errors")
        self.auth_failures = m.create_counter("sh.auth.failures")
        self.circuit_breaker_state_changes = m.create_counter("sh.circuit_breaker.state_changes")
        self.rag_empty_results = m.create_counter("sh.rag.empty_results")
        self._meter = m


M = _Metrics()


def _rebind_instruments() -> None:
    M.bind()


def observable_gauge(name: str, callback: Callable[[], Iterable[tuple[float, dict]]]) -> None:
    """Register an observable gauge, e.g. sh.beds.occupancy_ratio or sh.outbox.pending."""

    def _cb(options: CallbackOptions):
        try:
            return [Observation(v, attrs) for v, attrs in callback()]
        except Exception:
            return []

    metrics.get_meter("smarthospital").create_observable_gauge(name, callbacks=[_cb])


def safe_attrs(attrs: dict) -> dict:
    """Filter attributes before putting them on spans."""
    return _scrub(attrs)
