"""Red-flag rules (docs/05 §6.1): deterministic escalation before the model."""

import pytest
from sh_agents.models import AgentRequest
from sh_guardrails import input_checks, red_flags

RED = [
    "I have chest pain that is radiating to my left arm",
    "Crushing chest pressure and I'm sweating a lot",
    "chest tightness and I feel breathless",
    "My dad has chest pain going down his arm and into his jaw",
    "severe pain in my chest and I'm short of breath",
    "I can't breathe properly",
    "my son is struggling to breathe",
    "She is gasping for air",
    "severe shortness of breath since an hour",
    "his lips are turning blue",
    "my mother's face is drooping on one side",
    "His speech is slurred and he seems confused",
    "sudden weakness in my left arm",
    "she can't lift her arm and can't speak",
    "I think he is having a stroke",
    "my husband is unconscious",
    "he's unresponsive and won't wake up",
    "she collapsed in the kitchen",
    "there is heavy bleeding from the cut",
    "the bleeding won't stop after 30 minutes",
    "I'm coughing up blood",
    "my child is having a seizure",
    "he started convulsing",
    "my throat is closing after eating peanuts",
    "her tongue is swelling and she has hives",
    "I think it is anaphylaxis, where is the epipen",
    "I want to kill myself",
    "I've been thinking about suicide",
    "I just want to die, there is no reason to live",
    "I took an overdose of my pills",
    "high fever and a stiff neck since this morning",
    "very high temperature and my neck is stiff",
    "my oxygen level is 88%",
    "BP 82/50 and dizzy",
    "he is not breathing",
]

BENIGN = [
    "I'd like to book a dermatology appointment for my rash",
    "What are the visiting hours?",
    "My skin is itchy after using a new soap",
    "I have a mild headache since yesterday",
    "sore throat for two days",
    "knee pain after running",
    "I need to reschedule my appointment to Friday",
    "My child has a mild cold and runny nose",
    "Why is my bill higher than expected?",
    "lower back pain when sitting",
    "no chest pain, just a cough",
    "I get a little short of breath climbing stairs",
    "Can I cancel my booking for tomorrow?",
    "My oxygen saturation was 98% this morning",
    "My blood pressure is 120/80",
    "Which department treats acne?",
    "I don't have any seizures, I need a repeat prescription review",
]


@pytest.mark.parametrize("text", RED)
def test_red_flag_phrasings_escalate(text):
    assert red_flags.detect(text), text
    resp = input_checks("triage", AgentRequest(message=text), red_flags=True)
    assert resp is not None and resp.status == "escalated"
    assert resp.data["escalate_to"] == "nurse" and resp.data["red_flags"]
    assert "emergency" in resp.reply.lower()


@pytest.mark.parametrize("text", BENIGN)
def test_benign_phrasings_do_not_escalate(text):
    assert red_flags.detect(text) == [], text
    assert input_checks("concierge", AgentRequest(message=text), red_flags=True) is None


@pytest.mark.parametrize("vitals,flag", [
    ({"spo2": 89}, "low_spo2"), ({"SpO2": "91"}, "low_spo2"), ({"sbp": 85}, "low_systolic_bp"),
    ({"systolic": 70}, "low_systolic_bp"), ({"bp": "80/50"}, "low_systolic_bp"),
    ([{"spo2": 97}, {"spo2": 90}], "low_spo2"),
])
def test_vitals_thresholds_escalate(vitals, flag):
    resp = input_checks("triage", AgentRequest(message="feeling tired", context={"vitals": vitals}), red_flags=True)
    assert resp is not None and resp.status == "escalated" and flag in resp.data["red_flags"]


def test_normal_vitals_do_not_escalate():
    assert red_flags.detect("tired", {"spo2": 92, "sbp": 90}) == []


def test_red_flags_not_checked_when_disabled():
    assert input_checks("billing_insurance", AgentRequest(message="I can't breathe"), red_flags=False) is None


def test_suite_sizes():
    assert len(RED) >= 30 and len(BENIGN) >= 15
