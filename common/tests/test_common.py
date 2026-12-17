"""Unit tests for the shared package (no DB needed)."""

import json
import logging
import uuid

import httpx
import pytest

from sh_common import privacy
from sh_common.consumer import EventConsumer, InvalidEvent
from sh_common.errors import Conflict, DependencyUnavailable
from sh_common.events import EVENT_MODELS, TOPIC_OF, validate_data
from sh_common.http import CircuitBreaker, ServiceClient
from sh_common.logging import JsonFormatter
from sh_common.outbox import build_envelope


def test_patient_ref_is_stable_and_not_reversible():
    privacy.configure("k1")
    a = privacy.patient_ref("123e4567-e89b-12d3-a456-426614174000")
    assert a == privacy.patient_ref("123e4567-e89b-12d3-a456-426614174000")
    assert a.startswith("p_") and len(a) == 14 and "123e4567" not in a
    privacy.configure("k2")
    assert privacy.patient_ref("123e4567-e89b-12d3-a456-426614174000") != a
    assert privacy.patient_ref(None) is None


def test_every_event_has_topic():
    assert set(EVENT_MODELS) == set(TOPIC_OF)


def test_event_validation_rejects_unknown_fields():
    with pytest.raises(ValueError):
        validate_data("PatientRegistered", {"patient_id": "x", "mrn": "MRN-1", "name": "leak"})
    with pytest.raises(ValueError):
        validate_data("NoSuchEvent", {})


def test_envelope_has_required_fields():
    env = build_envelope("PatientRegistered", {"patient_id": str(uuid.uuid4()), "mrn": "MRN-000001"},
                         patient_id="abc")
    assert env["event_type"] == "PatientRegistered" and env["patient_ref"].startswith("p_")
    assert env["correlation_id"] and env["event_version"] == 1


def test_json_logger_drops_pii_fields():
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, "patient.registered", None, None)
    rec.phone = "+919999999999"
    rec.first_name = "Synthetic"
    rec.status = 201
    out = json.loads(JsonFormatter().format(rec))
    assert out["event"] == "patient.registered" and out["status"] == 201
    assert "phone" not in out and "first_name" not in out


def test_circuit_breaker_opens_and_half_opens():
    cb = CircuitBreaker("x", threshold=2, reset_after=0)
    cb.failure()
    assert cb.state == "closed"
    cb.failure()
    assert cb.state == "open"
    assert cb.allow() and cb.state == "half_open"
    cb.success()
    assert cb.state == "closed"


async def test_service_client_retries_then_maps_errors():
    calls = {"n": 0}

    def handler(req: httpx.Request):
        calls["n"] += 1
        assert req.headers["x-correlation-id"]
        if req.url.path == "/flaky" and calls["n"] < 3:
            return httpx.Response(503)
        if req.url.path == "/conflict":
            return httpx.Response(409, json={"error": {"code": "DB_CONFLICT", "message": "taken"}})
        return httpx.Response(200, json={"ok": True})

    c = ServiceClient("http://svc", "svc")
    c._client = httpx.AsyncClient(base_url="http://svc", transport=httpx.MockTransport(handler))
    assert await c.get("/flaky") == {"ok": True} and calls["n"] == 3
    with pytest.raises(Conflict):
        await c.post("/conflict")
    calls["n"] = -100
    with pytest.raises(DependencyUnavailable):  # POST without idempotency key is not retried
        await ServiceClient.request(c, "POST", "/flaky")


async def test_consumer_rejects_malformed_envelope():
    consumer = EventConsumer(sessionmaker=None, service="t", handlers={})
    with pytest.raises(InvalidEvent):
        await consumer.handle(b"{not json")
    with pytest.raises(InvalidEvent):
        await consumer.handle({"event_type": "PatientRegistered"})
    env = build_envelope("PatientRegistered", {"patient_id": "p", "mrn": "m"})
    assert await consumer.handle(env) == "ignored"  # no handler registered
