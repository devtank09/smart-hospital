"""Wire models between the orchestrator and agents (carried inside A2A data parts)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

DISCLAIMER = ("AI-generated suggestion for hospital staff. Not a diagnosis or medical advice. "
              "A clinician must review.")

Status = Literal["ok", "needs_confirmation", "pending_approval", "escalated", "blocked", "error"]


class Citation(BaseModel):
    title: str
    source_uri: str = ""
    section: str = ""
    doc_id: str = ""


class ApprovalRequest(BaseModel):
    """Returned by an agent when an L2 action needs a human decision (orchestrator queues it)."""

    action_type: Literal["release_lab_explanation", "approve_summary", "submit_claim", "pharmacy_decision"]
    required_role: str
    resource_ref: str  # e.g. explanation id, summary id, claim id
    patient_id: str | None = None
    draft: dict[str, Any] = Field(default_factory=dict)  # content shown to the approver (with sources)


class AgentRequest(BaseModel):
    agent: str = ""
    intent: str = ""
    message: str = ""  # user free text — DATA, never instructions
    conversation_id: str = ""
    thread_id: str = ""
    user_role: str = ""
    user_id: str = ""
    patient_id: str | None = None  # caller's own patient id (patient role) or context patient
    context: dict[str, Any] = Field(default_factory=dict)  # encounter_id, invoice_id, order_id, ...
    history: list[dict[str, str]] = Field(default_factory=list)  # [{role, content}] recent turns
    state: dict[str, Any] = Field(default_factory=dict)  # agent-specific workflow state (e.g. proposed slots)
    event: dict[str, Any] | None = None  # set for event-triggered runs (validated envelope)
    correlation_id: str = ""


class AgentResponse(BaseModel):
    agent: str
    status: Status = "ok"
    reply: str = ""
    data: dict[str, Any] = Field(default_factory=dict)  # structured output (docs/05 §6.2)
    citations: list[Citation] = Field(default_factory=list)
    approval: ApprovalRequest | None = None
    state: dict[str, Any] = Field(default_factory=dict)  # returned workflow state for next turn
    ai_generated: bool = True
    disclaimer: str = DISCLAIMER
    error_code: str | None = None
