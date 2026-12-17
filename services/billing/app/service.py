"""Billing application logic shared by the REST API and the event handlers: accounts, charges, invoices, PDFs."""

from __future__ import annotations

import asyncio
import io
import logging
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import Account, Charge, Invoice, InvoiceCounter, InvoiceLine, Tariff
from app.domain import compute_totals, invoice_number, money
from sh_common.config import ServiceSettings
from sh_common.errors import ValidationFailed
from sh_common.outbox import publish_event

log = logging.getLogger(__name__)


class BillingSettings(ServiceSettings):
    service_name: str = "billing-service"
    topic_name: str = "billing-events"
    subscription_name: str = "billing"
    consume_topics: str = "patient-events,emr-events,lab-events,pharmacy-events,bed-events"
    tax_rate: Decimal = Decimal("0")  # medical services are tax-exempt by default
    policy_cap: Decimal = Decimal("200000")
    default_drug_price: Decimal = Decimal("10.00")
    blob_connection_string: str = ""  # local (Azurite) / dev
    blob_account_url: str = ""  # cloud: managed identity
    invoice_container: str = "invoices"
    invoice_local_dir: str = ""  # fallback when no blob storage is configured
    pdf_sas_minutes: int = 10
    blob_timeout_seconds: int = 10


_settings: BillingSettings = BillingSettings(database_url="unset")


def configure(settings: BillingSettings) -> None:
    global _settings
    _settings = settings


def settings() -> BillingSettings:
    return _settings


# ---------------------------------------------------------------- accounts & charges
async def opd_account(s: AsyncSession, patient_id: uuid.UUID) -> Account:
    acc = (await s.execute(select(Account).where(Account.patient_id == patient_id, Account.type == "opd")
                           .order_by(Account.created_at))).scalars().first()
    if acc is None:
        acc = Account(patient_id=patient_id, type="opd", status="open")
        s.add(acc)
        await s.flush()
    return acc


async def target_account(s: AsyncSession, patient_id: uuid.UUID) -> Account:
    """Charges go to the patient's open IPD account if there is one, else to the OPD account."""
    ipd = (await s.execute(select(Account).where(Account.patient_id == patient_id, Account.type == "ipd",
                                                 Account.status == "open").order_by(Account.created_at.desc()))
           ).scalars().first()
    return ipd or await opd_account(s, patient_id)


async def ipd_account(s: AsyncSession, admission_id: uuid.UUID) -> Account | None:
    return (await s.execute(select(Account).where(Account.admission_id == admission_id))).scalar_one_or_none()


async def add_charge(s: AsyncSession, account: Account, source_event_id: str, tariff_code: str, qty: int,
                     source_ref: str = "", occurred_at: datetime | None = None) -> Charge | None:
    """Idempotent: (source_event_id, tariff_code, source_ref) is unique. Unknown tariffs are skipped."""
    tariff = await s.get(Tariff, tariff_code)
    if tariff is None:
        log.warning("billing.unknown_tariff", extra={"resource_id": tariff_code})
        return None
    eid = uuid.UUID(source_event_id)
    existing = (await s.execute(select(Charge).where(Charge.source_event_id == eid,
                                                     Charge.tariff_code == tariff_code,
                                                     Charge.source_ref == source_ref))).scalar_one_or_none()
    if existing is not None:
        return existing
    qty = max(1, int(qty))
    ch = Charge(account_id=account.id, source_event_id=eid, source_ref=source_ref, tariff_code=tariff_code,
                description=tariff.description, qty=qty, unit_price=money(tariff.price),
                amount=money(tariff.price * qty), claim_code=tariff.claim_code,
                occurred_at=occurred_at or datetime.now(UTC))
    s.add(ch)
    await s.flush()
    return ch


# ---------------------------------------------------------------- invoices
async def _next_seq(s: AsyncSession, year: int) -> int:
    stmt = (pg_insert(InvoiceCounter).values(year=year, last=1)
            .on_conflict_do_update(index_elements=[InvoiceCounter.year], set_={"last": InvoiceCounter.last + 1})
            .returning(InvoiceCounter.last))
    return (await s.execute(stmt)).scalar_one()


async def create_invoice(s: AsyncSession, account: Account) -> tuple[Invoice, list[InvoiceLine]]:
    """Itemise every open charge of the account exactly once (T18). Publishes InvoiceGenerated (outbox).
    The caller commits."""
    if account.status == "void":
        raise ValidationFailed("Account is void")
    charges = (await s.execute(select(Charge).where(Charge.account_id == account.id, Charge.status == "open")
                               .order_by(Charge.occurred_at, Charge.id).with_for_update())).scalars().all()
    if not charges:
        raise ValidationFailed("No uninvoiced charges on this account")
    totals = compute_totals([c.amount for c in charges], settings().tax_rate)
    now = datetime.now(UTC)
    inv = Invoice(number=invoice_number(now.year, await _next_seq(s, now.year)), account_id=account.id,
                  patient_id=account.patient_id, type=account.type, subtotal=totals.subtotal, tax=totals.tax,
                  total=totals.total, amount_paid=Decimal("0"), status="issued", issued_at=now)
    s.add(inv)
    await s.flush()
    lines = []
    for c in charges:
        ln = InvoiceLine(invoice_id=inv.id, charge_id=c.id, tariff_code=c.tariff_code, claim_code=c.claim_code,
                         description=c.description, qty=c.qty, unit_price=c.unit_price, amount=c.amount)
        s.add(ln)
        lines.append(ln)
        c.status = "invoiced"
    assert sum((ln.amount for ln in lines), Decimal("0")) == inv.subtotal  # T18 invariant
    if account.type == "ipd":
        account.status = "invoiced"
    await s.flush()
    await publish_event(s, "InvoiceGenerated", {"invoice_id": str(inv.id), "patient_id": str(inv.patient_id),
                                                "amount": float(inv.total), "type": inv.type},
                        patient_id=inv.patient_id)
    inv.pdf_blob_path = await store_pdf(inv.number, render_pdf(inv, lines))
    return inv, lines


# ---------------------------------------------------------------- PDF
def render_pdf(inv: Invoice, lines: list[InvoiceLine]) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    _, h = A4
    y = h - 60
    c.setFont("Helvetica-Bold", 14)
    c.drawString(50, y, f"Smart Hospital - Invoice {inv.number}")
    c.setFont("Helvetica", 9)
    y -= 18
    c.drawString(50, y, f"Type: {inv.type.upper()}   Issued: {inv.issued_at:%Y-%m-%d}   Patient: {inv.patient_id}")
    y -= 24
    c.setFont("Helvetica-Bold", 9)
    for x, t in ((50, "Description"), (300, "Claim code"), (400, "Qty"), (440, "Unit"), (500, "Amount")):
        c.drawString(x, y, t)
    c.setFont("Helvetica", 9)
    for ln in lines:
        y -= 14
        if y < 80:
            c.showPage()
            c.setFont("Helvetica", 9)
            y = h - 60
        c.drawString(50, y, ln.description[:48])
        c.drawString(300, y, ln.claim_code or "-")
        c.drawRightString(425, y, str(ln.qty))
        c.drawRightString(485, y, f"{ln.unit_price:.2f}")
        c.drawRightString(545, y, f"{ln.amount:.2f}")
    y -= 24
    for label, v in (("Subtotal", inv.subtotal), ("Tax", inv.tax), ("Total", inv.total)):
        c.drawString(400, y, label)
        c.drawRightString(545, y, f"{v:.2f}")
        y -= 14
    c.setFont("Helvetica-Oblique", 7)
    c.drawString(50, 40, "Synthetic data - training environment.")
    c.save()
    return buf.getvalue()


def _local_dir() -> Path:
    return Path(settings().invoice_local_dir or Path(tempfile.gettempdir()) / "invoices")


def _blob_service():
    from azure.storage.blob import BlobServiceClient

    st = settings()
    if st.blob_connection_string:
        return BlobServiceClient.from_connection_string(st.blob_connection_string,
                                                        connection_timeout=st.blob_timeout_seconds,
                                                        read_timeout=st.blob_timeout_seconds)
    from azure.identity import DefaultAzureCredential  # cloud: managed identity

    return BlobServiceClient(st.blob_account_url, credential=DefaultAzureCredential(),
                             connection_timeout=st.blob_timeout_seconds, read_timeout=st.blob_timeout_seconds)


def _upload(name: str, data: bytes) -> None:
    from azure.core.exceptions import ResourceExistsError
    from azure.storage.blob import ContentSettings

    svc = _blob_service()
    container = svc.get_container_client(settings().invoice_container)
    try:
        container.create_container()
    except ResourceExistsError:
        pass
    container.upload_blob(name, data, overwrite=True, content_settings=ContentSettings(content_type="application/pdf"))


async def store_pdf(number: str, data: bytes) -> str | None:
    """Store the PDF in Blob (``blob:<container>/<name>``) or the local dir (``file:<path>``).
    Never raises: a storage outage must not fail invoice creation (the PDF can be rendered on demand)."""
    name = f"{number}.pdf"
    st = settings()
    try:
        if st.blob_connection_string or st.blob_account_url:
            await asyncio.wait_for(asyncio.to_thread(_upload, name, data), timeout=st.blob_timeout_seconds + 5)
            return f"blob:{st.invoice_container}/{name}"
        d = _local_dir()
        await asyncio.to_thread(d.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread((d / name).write_bytes, data)
        return f"file:{d / name}"
    except Exception as e:  # noqa: BLE001
        log.warning("billing.pdf_store_failed", extra={"error_code": "DEP_UNAVAILABLE", "reason": type(e).__name__,
                                                       "resource_id": number})
        return None


def _sas_url(blob_path: str) -> str:
    from azure.storage.blob import BlobSasPermissions, generate_blob_sas

    container, name = blob_path.removeprefix("blob:").split("/", 1)
    svc = _blob_service()
    expiry = datetime.now(UTC) + timedelta(minutes=settings().pdf_sas_minutes)
    if settings().blob_connection_string:
        sas = generate_blob_sas(svc.account_name, container, name, account_key=svc.credential.account_key,
                                permission=BlobSasPermissions(read=True), expiry=expiry)
    else:
        key = svc.get_user_delegation_key(datetime.now(UTC) - timedelta(minutes=5), expiry)
        sas = generate_blob_sas(svc.account_name, container, name, user_delegation_key=key,
                                permission=BlobSasPermissions(read=True), expiry=expiry)
    return f"{svc.get_blob_client(container, name).url}?{sas}"


async def pdf_url(inv: Invoice) -> str | None:
    """Short-lived SAS URL for blob-stored PDFs; None when the PDF is not in Blob."""
    if inv.pdf_blob_path and inv.pdf_blob_path.startswith("blob:"):
        return await asyncio.to_thread(_sas_url, inv.pdf_blob_path)
    return None
