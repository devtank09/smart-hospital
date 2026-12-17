import { useCallback, useState } from "react";
import { api, getToken, newId, rows, type Row } from "../api/client";
import { serviceUrl } from "../api/routes";
import { asArr, asObj, fmt, str } from "../api/format";
import { useAction, useLoad } from "../api/useLoad";
import { useAuth } from "../auth/context";
import { Chat } from "../components/Chat";
import { SlotPicker } from "../components/SlotPicker";
import { AiNotice, Badge, Card, ErrorBox, Field, KeyValues, Loading, Success, Table } from "../components/ui";

function usePatientId(): string {
  return str(useAuth().claims?.patient_id);
}

export function BookAppointment() {
  const patientId = usePatientId();
  const action = useAction();
  const [booked, setBooked] = useState<Row | null>(null);

  async function book(slot: Row) {
    const res = await action.run(
      () =>
        api<Row>("appointments", "/v1/appointments", {
          method: "POST",
          idempotent: true,
          body: { patient_id: patientId, doctor_id: slot.doctor_id, slot_start: slot.slot_start, channel: "portal" },
        }),
      "Appointment booked.",
    );
    if (res) setBooked(res);
  }

  return (
    <Card title="Book an appointment">
      <SlotPicker onPick={(s) => void book(s)} busy={action.busy} />
      <ErrorBox error={action.error} />
      <Success message={action.message} />
      {booked && <KeyValues data={booked} keys={["code", "slot_start", "status", "doctor_id"]} />}
    </Card>
  );
}

export function MyAppointments() {
  const patientId = usePatientId();
  const loader = useCallback(() => api("appointments", "/v1/appointments", { query: { patient_id: patientId } }), [patientId]);
  const list = useLoad(loader);
  const action = useAction();
  const [rescheduling, setRescheduling] = useState<Row | null>(null);

  async function cancel(r: Row) {
    const reason = window.prompt("Reason for cancelling (optional)") ?? undefined;
    if (reason === undefined) return;
    await action.run(
      () => api("appointments", `/v1/appointments/${str(r.id)}/cancel`, { method: "POST", body: { reason } }),
      "Appointment cancelled.",
    );
    void list.reload();
  }

  async function reschedule(slot: Row) {
    if (!rescheduling) return;
    const ok = await action.run(
      () =>
        api("appointments", `/v1/appointments/${str(rescheduling.id)}`, {
          method: "PUT",
          body: { slot_start: slot.slot_start, doctor_id: slot.doctor_id, version: rescheduling.version },
        }),
      "Appointment rescheduled.",
    );
    if (ok !== undefined) {
      setRescheduling(null);
      void list.reload();
    }
  }

  return (
    <>
      <Card title="My appointments">
        <Loading show={list.loading} />
        <ErrorBox error={list.error} />
        <ErrorBox error={action.error} />
        <Success message={action.message} />
        <Table
          rows={rows(list.data)}
          columns={[
            { key: "code", label: "Code" },
            { key: "slot_start", label: "When" },
            { key: "department_id", label: "Department", render: (r) => fmt(r.department_code ?? r.department_id) },
            { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
            {
              key: "actions",
              label: "",
              render: (r) =>
                r.status === "booked" ? (
                  <div className="row">
                    <button className="secondary" onClick={() => setRescheduling(r)}>
                      Reschedule
                    </button>
                    <button className="danger" onClick={() => void cancel(r)}>
                      Cancel
                    </button>
                  </div>
                ) : null,
            },
          ]}
        />
      </Card>
      {rescheduling && (
        <Card
          title={`Reschedule ${fmt(rescheduling.code)}`}
          actions={
            <button className="secondary" onClick={() => setRescheduling(null)}>
              Close
            </button>
          }
        >
          <SlotPicker onPick={(s) => void reschedule(s)} pickLabel="Move here" busy={action.busy} />
        </Card>
      )}
    </>
  );
}

/** Opens the invoice PDF: the endpoint returns a short-lived SAS redirect (or JSON {url}). */
async function openInvoicePdf(invoiceId: string) {
  const res = await fetch(serviceUrl("billing", `/v1/invoices/${invoiceId}/pdf`), {
    headers: { Authorization: `Bearer ${getToken() ?? ""}`, "x-correlation-id": newId() },
  });
  if (!res.ok) throw new Error(`Could not get the PDF (HTTP ${res.status}).`);
  const type = res.headers.get("content-type") ?? "";
  if (type.includes("json")) {
    const body = (await res.json()) as { url?: string };
    if (body.url) window.open(body.url, "_blank", "noopener");
    return;
  }
  const blob = await res.blob();
  window.open(URL.createObjectURL(blob), "_blank", "noopener");
}

export function InvoiceDetail({ id }: { id: string }) {
  const loader = useCallback(() => api<Row>("billing", `/v1/invoices/${id}`), [id]);
  const inv = useLoad(loader);
  const pdf = useAction();
  const d = inv.data ?? {};
  return (
    <Card title={`Invoice ${fmt(d.number ?? id)}`}>
      <Loading show={inv.loading} />
      <ErrorBox error={inv.error} />
      {inv.data && (
        <>
          <KeyValues data={d} keys={["number", "type", "status", "subtotal", "tax", "total"]} />
          <Table
            rows={asArr(d.lines)}
            columns={[
              { key: "description", label: "Item" },
              { key: "qty", label: "Qty" },
              { key: "unit_price", label: "Unit price" },
              { key: "amount", label: "Amount" },
            ]}
          />
          <button className="secondary" disabled={pdf.busy} onClick={() => void pdf.run(() => openInvoicePdf(id))}>
            Download PDF
          </button>
          <ErrorBox error={pdf.error} />
        </>
      )}
    </Card>
  );
}

export function MyBills() {
  const patientId = usePatientId();
  const loader = useCallback(() => api("billing", "/v1/invoices", { query: { patient_id: patientId } }), [patientId]);
  const list = useLoad(loader);
  const [open, setOpen] = useState<string | null>(null);
  return (
    <>
      <Card title="My bills">
        <Loading show={list.loading} />
        <ErrorBox error={list.error} />
        <Table
          rows={rows(list.data)}
          empty="No invoices yet."
          columns={[
            { key: "number", label: "Number" },
            { key: "type", label: "Type" },
            { key: "total", label: "Total" },
            { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
            { key: "created_at", label: "Date" },
            { key: "open", label: "", render: (r) => <button onClick={() => setOpen(str(r.id))}>View</button> },
          ]}
        />
      </Card>
      {open && <InvoiceDetail key={open} id={open} />}
    </>
  );
}

function ResultView({ data }: { data: Row }) {
  const explanation = asObj(data.explanation);
  return (
    <div className="card inner">
      <p className="small muted">Order {fmt(data.order_id ?? data.id)} · {fmt(data.resulted_at)}</p>
      <Table
        rows={asArr(data.results)}
        columns={[
          { key: "test_code", label: "Test" },
          { key: "value", label: "Value" },
          { key: "unit", label: "Unit" },
          { key: "flag", label: "Flag", render: (r) => <Badge value={r.flag} /> },
        ]}
      />
      {(explanation.text || typeof data.explanation === "string") && (
        <div>
          <AiNotice />
          <p className="small muted">Reviewed and released by your doctor.</p>
          <p>{fmt(explanation.text ?? data.explanation)}</p>
        </div>
      )}
    </div>
  );
}

export function MyResults() {
  const patientId = usePatientId();
  const loader = useCallback(() => api("lab", "/v1/lab/results", { query: { patient_id: patientId } }), [patientId]);
  const list = useLoad(loader);
  const [orderId, setOrderId] = useState("");
  const one = useAction();
  const [single, setSingle] = useState<Row | null>(null);

  return (
    <Card title="My lab results">
      <p className="small muted">Only results your doctor has reviewed and released are shown.</p>
      <Loading show={list.loading} />
      <ErrorBox error={list.error} />
      {rows(list.data).map((r, i) => (
        <ResultView key={i} data={r} />
      ))}
      {!list.loading && rows(list.data).length === 0 && <p className="muted">No released results.</p>}
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          void one.run(async () => setSingle(await api<Row>("lab", `/v1/lab/results/${orderId.trim()}`)));
        }}
      >
        <Field label="Look up by order id">
          <input value={orderId} onChange={(e) => setOrderId(e.target.value)} required />
        </Field>
        <button disabled={one.busy}>Show</button>
      </form>
      <ErrorBox error={one.error} />
      {single && <ResultView data={single} />}
    </Card>
  );
}

export function PatientAssistant() {
  const patientId = usePatientId();
  return (
    <Chat
      title="Hospital assistant"
      placeholder="e.g. Book a dermatology appointment next Tuesday morning"
      fixedContext={patientId ? { patient_id: patientId } : {}}
    />
  );
}
