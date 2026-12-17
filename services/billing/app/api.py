"""Billing & Insurance REST API v1 (docs/03 §8). Roles per docs/06 §2."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import service
from app.db_models import Account, Charge, Claim, Invoice, InvoiceLine, Payment, Tariff
from app.domain import mock_insurer_submit, money, payment_status, precheck
from sh_common.app import SessionDep
from sh_common.audit import audit
from sh_common.auth import Caller, require_role
from sh_common.errors import Conflict, DependencyUnavailable, NotFound, ValidationFailed
from sh_common.outbox import publish_event
from sh_common.telemetry import M

router = APIRouter(prefix="/v1", tags=["billing"])

BIL = require_role("billing_officer")
INVOICE_READ = require_role("billing_officer", "patient", "admin", "system")
PDF_READ = require_role("billing_officer", "patient", "admin")
CHARGES_READ = require_role("billing_officer", "admin", "system")
PRECHECK = require_role("billing_officer", "system")
STATS = require_role("admin", "billing_officer")
INVOICE_STATUSES = ("issued", "partially_paid", "paid")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InvoiceIn(_In):
    account_id: uuid.UUID


class PaymentIn(_In):
    invoice_id: uuid.UUID
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    method: Literal["cash", "card", "insurance"]


class PrecheckIn(_In):
    invoice_id: uuid.UUID
    documents: list[str] = Field(default_factory=list, max_length=50)
    insurance_id: str | None = Field(default=None, max_length=60)


# ---------------------------------------------------------------- serialisers
def line_out(ln: InvoiceLine) -> dict:
    return {"charge_id": str(ln.charge_id), "tariff_code": ln.tariff_code, "claim_code": ln.claim_code,
            "description": ln.description, "qty": ln.qty, "unit_price": str(ln.unit_price), "amount": str(ln.amount)}


def invoice_out(inv: Invoice, lines: list[InvoiceLine] | None = None) -> dict:
    out = {"id": str(inv.id), "number": inv.number, "account_id": str(inv.account_id),
           "patient_id": str(inv.patient_id), "type": inv.type, "subtotal": str(inv.subtotal), "tax": str(inv.tax),
           "total": str(inv.total), "amount_paid": str(inv.amount_paid),
           "balance": str(money(inv.total - inv.amount_paid)), "status": inv.status,
           "pdf_available": inv.pdf_blob_path is not None, "issued_at": inv.issued_at.isoformat()}
    if lines is not None:
        out["lines"] = [line_out(ln) for ln in lines]
    return out


def account_out(a: Account) -> dict:
    return {"id": str(a.id), "patient_id": str(a.patient_id), "type": a.type,
            "admission_id": str(a.admission_id) if a.admission_id else None, "ward_type": a.ward_type,
            "status": a.status, "created_at": a.created_at.isoformat()}


def charge_out(c: Charge) -> dict:
    return {"id": str(c.id), "account_id": str(c.account_id), "tariff_code": c.tariff_code,
            "description": c.description, "qty": c.qty, "unit_price": str(c.unit_price), "amount": str(c.amount),
            "claim_code": c.claim_code, "status": c.status, "occurred_at": c.occurred_at.isoformat()}


def claim_out(c: Claim) -> dict:
    return {"id": str(c.id), "invoice_id": str(c.invoice_id), "insurer": c.insurer, "status": c.status,
            "documents": c.documents, "findings": c.precheck_findings, "ready": not c.precheck_findings,
            "insurer_ref": c.insurer_ref, "submitted_at": c.submitted_at.isoformat() if c.submitted_at else None}


# ---------------------------------------------------------------- helpers
async def _invoice(s: AsyncSession, invoice_id: uuid.UUID, caller: Caller, lock: bool = False) -> Invoice:
    q = select(Invoice).where(Invoice.id == invoice_id)
    if lock:
        q = q.with_for_update()
    inv = (await s.execute(q)).scalar_one_or_none()
    if inv is None:
        raise NotFound("Invoice not found")
    if caller.role == "patient" and not caller.is_patient_self(inv.patient_id):
        await audit(s, caller, "read", "invoice", invoice_id, patient_id=inv.patient_id, outcome="denied",
                    commit=True)
    caller.assert_patient_scope(inv.patient_id)
    return inv


async def _lines(s: AsyncSession, invoice_id: uuid.UUID) -> list[InvoiceLine]:
    return list((await s.execute(select(InvoiceLine).where(InvoiceLine.invoice_id == invoice_id)
                                 .order_by(InvoiceLine.description))).scalars())


# ---------------------------------------------------------------- invoices
@router.post("/invoices", status_code=201)
async def create_invoice(body: InvoiceIn, caller: Caller = Depends(BIL), s: AsyncSession = Depends(SessionDep)):
    acc = (await s.execute(select(Account).where(Account.id == body.account_id).with_for_update())
           ).scalar_one_or_none()
    if acc is None:
        raise NotFound("Account not found")
    if acc.status != "open":
        raise Conflict(f"Account is {acc.status}")
    inv, lines = await service.create_invoice(s, acc)
    await audit(s, caller, "create", "invoice", inv.id, patient_id=inv.patient_id)
    await s.commit()
    M.invoices_generated.add(1, {"type": inv.type})
    return invoice_out(inv, lines)


@router.get("/invoices")
async def list_invoices(patient_id: uuid.UUID | None = None, status: str | None = None,
                        type_: Literal["opd", "ipd"] | None = Query(None, alias="type"),
                        page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                        caller: Caller = Depends(INVOICE_READ), s: AsyncSession = Depends(SessionDep)):
    if caller.role == "patient":
        if patient_id is not None:
            caller.assert_patient_scope(patient_id)
        patient_id = uuid.UUID(str(caller.patient_id)) if caller.patient_id else uuid.UUID(int=0)
    if status and status not in INVOICE_STATUSES:
        raise ValidationFailed(f"status must be one of {', '.join(INVOICE_STATUSES)}")
    conds = []
    if patient_id:
        conds.append(Invoice.patient_id == patient_id)
    if status:
        conds.append(Invoice.status == status)
    if type_:
        conds.append(Invoice.type == type_)
    total = (await s.execute(select(func.count()).select_from(Invoice).where(*conds))).scalar_one()
    rows = (await s.execute(select(Invoice).where(*conds).order_by(Invoice.issued_at.desc())
                            .offset((page - 1) * page_size).limit(page_size))).scalars().all()
    await audit(s, caller, "read", "invoice_list", patient_id or "all", patient_id=patient_id, commit=True)
    return {"items": [invoice_out(i) for i in rows], "page": page, "page_size": page_size, "total": total}


@router.get("/invoices/{invoice_id}")
async def get_invoice(invoice_id: uuid.UUID, caller: Caller = Depends(INVOICE_READ),
                      s: AsyncSession = Depends(SessionDep)):
    inv = await _invoice(s, invoice_id, caller)
    out = invoice_out(inv, await _lines(s, invoice_id))
    out["payments"] = [{"id": str(p.id), "amount": str(p.amount), "method": p.method,
                        "received_at": p.received_at.isoformat()}
                       for p in (await s.execute(select(Payment).where(Payment.invoice_id == invoice_id)
                                                 .order_by(Payment.received_at))).scalars()]
    await audit(s, caller, "read", "invoice", invoice_id, patient_id=inv.patient_id, commit=True)
    return out


@router.get("/invoices/{invoice_id}/pdf")
async def get_invoice_pdf(invoice_id: uuid.UUID, caller: Caller = Depends(PDF_READ),
                          s: AsyncSession = Depends(SessionDep)):
    """Short-lived SAS URL when the PDF is in Blob; otherwise the raw streaming endpoint."""
    inv = await _invoice(s, invoice_id, caller)
    await audit(s, caller, "read", "invoice_pdf", invoice_id, patient_id=inv.patient_id, commit=True)
    try:
        url = await service.pdf_url(inv)
    except Exception as e:  # noqa: BLE001
        raise DependencyUnavailable("Invoice storage unavailable") from e
    if url:
        return {"url": url, "expires_in": service.settings().pdf_sas_minutes * 60}
    return {"url": f"/v1/invoices/{invoice_id}/pdf/raw", "expires_in": None}


@router.get("/invoices/{invoice_id}/pdf/raw")
async def get_invoice_pdf_raw(invoice_id: uuid.UUID, caller: Caller = Depends(PDF_READ),
                              s: AsyncSession = Depends(SessionDep)):
    inv = await _invoice(s, invoice_id, caller)
    data = service.render_pdf(inv, await _lines(s, invoice_id))
    await audit(s, caller, "read", "invoice_pdf", invoice_id, patient_id=inv.patient_id, commit=True)
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{inv.number}.pdf"'})


# ---------------------------------------------------------------- accounts & charges
@router.get("/accounts")
async def list_accounts(patient_id: uuid.UUID | None = None, status: str | None = None,
                        caller: Caller = Depends(require_role("billing_officer", "admin", "system", "patient")),
                        s: AsyncSession = Depends(SessionDep)):
    if caller.role == "patient":
        if patient_id is not None:
            caller.assert_patient_scope(patient_id)
        patient_id = uuid.UUID(str(caller.patient_id)) if caller.patient_id else uuid.UUID(int=0)
    q = select(Account)
    if patient_id:
        q = q.where(Account.patient_id == patient_id)
    if status:
        q = q.where(Account.status == status)
    rows = (await s.execute(q.order_by(Account.created_at.desc()).limit(200))).scalars().all()
    await audit(s, caller, "read", "account_list", patient_id or "all", patient_id=patient_id, commit=True)
    return {"items": [account_out(a) for a in rows]}


@router.get("/accounts/{account_id}/charges")
async def get_charges(account_id: uuid.UUID, caller: Caller = Depends(CHARGES_READ),
                      s: AsyncSession = Depends(SessionDep)):
    acc = await s.get(Account, account_id)
    if acc is None:
        raise NotFound("Account not found")
    rows = (await s.execute(select(Charge).where(Charge.account_id == account_id)
                            .order_by(Charge.occurred_at))).scalars().all()
    await audit(s, caller, "read", "charges", account_id, patient_id=acc.patient_id, commit=True)
    return {"account": account_out(acc), "items": [charge_out(c) for c in rows],
            "open_total": str(money(sum((c.amount for c in rows if c.status == "open"), Decimal("0"))))}


@router.get("/tariffs")
async def list_tariffs(caller: Caller = Depends(require_role("billing_officer", "admin", "system")),
                       s: AsyncSession = Depends(SessionDep)):
    rows = (await s.execute(select(Tariff).order_by(Tariff.code))).scalars().all()
    return {"items": [{"code": t.code, "description": t.description, "price": str(t.price),
                       "claim_code": t.claim_code} for t in rows]}


# ---------------------------------------------------------------- payments
@router.post("/payments", status_code=201)
async def record_payment(body: PaymentIn, caller: Caller = Depends(BIL), s: AsyncSession = Depends(SessionDep)):
    inv = await _invoice(s, body.invoice_id, caller, lock=True)
    if inv.status == "paid":
        raise Conflict("Invoice already paid")
    amount = money(body.amount)
    if amount > money(inv.total - inv.amount_paid):
        raise ValidationFailed("Payment exceeds the outstanding balance",
                               details=[{"field": "amount", "issue": "exceeds_balance"}])
    p = Payment(invoice_id=inv.id, amount=amount, method=body.method, received_by=caller.actor_id)
    s.add(p)
    inv.amount_paid = money(inv.amount_paid + amount)
    inv.status = payment_status(inv.total, inv.amount_paid)
    await s.flush()
    await publish_event(s, "PaymentReceived", {"invoice_id": str(inv.id), "payment_id": str(p.id),
                                               "amount": float(amount), "patient_id": str(inv.patient_id)},
                        patient_id=inv.patient_id)
    await audit(s, caller, "create", "payment", p.id, patient_id=inv.patient_id)
    await s.commit()
    return {"id": str(p.id), "invoice_id": str(inv.id), "amount": str(amount), "method": p.method,
            "invoice_status": inv.status, "balance": str(money(inv.total - inv.amount_paid))}


# ---------------------------------------------------------------- claims
@router.post("/claims/precheck")
async def precheck_claim(body: PrecheckIn, caller: Caller = Depends(PRECHECK), s: AsyncSession = Depends(SessionDep)):
    """Deterministic claim pre-check (BIL-2, backs the precheck_claim tool). Persists the claim (prechecked)."""
    inv = await _invoice(s, body.invoice_id, caller)
    lines = [line_out(ln) for ln in await _lines(s, inv.id)]
    findings = precheck(inv.type, inv.total, lines, body.documents, body.insurance_id,
                        service.settings().policy_cap)
    claim = (await s.execute(select(Claim).where(Claim.invoice_id == inv.id,
                                                 Claim.status.in_(("draft", "prechecked", "rejected")))
                             .order_by(Claim.created_at.desc()))).scalars().first()
    if claim is None:
        claim = Claim(invoice_id=inv.id, insurer="mock-insurer")
        s.add(claim)
    claim.status = "prechecked"
    claim.documents = sorted({d.strip().lower() for d in body.documents})
    claim.insurance_id = body.insurance_id or claim.insurance_id
    claim.precheck_findings = findings
    await s.flush()
    await audit(s, caller, "create", "claim", claim.id, patient_id=inv.patient_id)
    await s.commit()
    return {"claim_id": str(claim.id), "invoice_id": str(inv.id), "status": claim.status, "findings": findings,
            "ready": not findings}


@router.get("/claims/{claim_id}")
async def get_claim(claim_id: uuid.UUID, caller: Caller = Depends(require_role("billing_officer", "admin", "system")),
                    s: AsyncSession = Depends(SessionDep)):
    c = await s.get(Claim, claim_id)
    if c is None:
        raise NotFound("Claim not found")
    return claim_out(c)


@router.post("/claims/{claim_id}/submit")
async def submit_claim(claim_id: uuid.UUID, caller: Caller = Depends(BIL), s: AsyncSession = Depends(SessionDep)):
    """L2: executed with the approving billing officer's token. Calls the in-service mock insurer."""
    c = (await s.execute(select(Claim).where(Claim.id == claim_id).with_for_update())).scalar_one_or_none()
    if c is None:
        raise NotFound("Claim not found")
    if c.status != "prechecked":
        raise Conflict(f"Claim is {c.status}; run the pre-check first")
    if c.precheck_findings:
        raise Conflict("Resolve the pre-check findings before submission",
                       details=[{"field": f["code"], "issue": f.get("missing_item") or "unresolved"}
                                for f in c.precheck_findings])
    inv = await s.get(Invoice, c.invoice_id)
    c.status, c.submitted_by, c.submitted_at = "submitted", caller.actor_id, datetime.now(UTC)
    result = mock_insurer_submit(inv.number, inv.total, c.precheck_findings, service.settings().policy_cap)
    c.status, c.insurer_ref = result["status"], result["insurer_ref"]
    await audit(s, caller, "approve", "claim", c.id, patient_id=inv.patient_id)
    await s.commit()
    return {**claim_out(c), "insurer_response": result}


# ---------------------------------------------------------------- stats
@router.get("/stats/billing")
async def billing_stats(caller: Caller = Depends(STATS), s: AsyncSession = Depends(SessionDep)):
    """Aggregates only (no patient identifiers)."""
    by_status = {st: {"count": n, "total": str(money(t or 0))} for st, n, t in (await s.execute(
        select(Invoice.status, func.count(), func.sum(Invoice.total)).group_by(Invoice.status))).all()}
    by_type = {ty: {"count": n, "total": str(money(t or 0))} for ty, n, t in (await s.execute(
        select(Invoice.type, func.count(), func.sum(Invoice.total)).group_by(Invoice.type))).all()}
    billed, paid = (await s.execute(select(func.coalesce(func.sum(Invoice.total), 0),
                                           func.coalesce(func.sum(Invoice.amount_paid), 0)))).one()
    claims = dict((await s.execute(select(Claim.status, func.count()).group_by(Claim.status))).all())
    open_charges = (await s.execute(select(func.coalesce(func.sum(Charge.amount), 0))
                                    .where(Charge.status == "open"))).scalar_one()
    return {"invoices_by_status": by_status, "invoices_by_type": by_type, "total_billed": str(money(billed)),
            "total_paid": str(money(paid)), "outstanding": str(money(billed - paid)),
            "unbilled_charges": str(money(open_charges)), "claims_by_status": claims}
