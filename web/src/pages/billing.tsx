import { useCallback, useState } from "react";
import { api, rows, type Row } from "../api/client";
import { asArr, fmt, str } from "../api/format";
import { useAction, useLoad } from "../api/useLoad";
import { Badge, Card, ErrorBox, Field, Loading, Success, Table } from "../components/ui";
import { InvoiceDetail } from "./patient";

export function Invoices() {
  const [filter, setFilter] = useState({ status: "", patient_id: "" });
  const loader = useCallback(() => api("billing", "/v1/invoices", { query: filter }), [filter]);
  const list = useLoad(loader);
  const [selected, setSelected] = useState<string | null>(null);
  const [accountId, setAccountId] = useState("");
  const gen = useAction();
  const [charges, setCharges] = useState<Row[] | null>(null);

  async function viewCharges() {
    const r = await gen.run(() => api("billing", `/v1/accounts/${accountId.trim()}/charges`));
    if (r !== undefined) setCharges(rows(r));
  }

  async function generate() {
    const inv = await gen.run(
      () => api<Row>("billing", "/v1/invoices", { method: "POST", body: { account_id: accountId.trim() }, idempotent: true }),
      "Invoice generated.",
    );
    if (inv) {
      setSelected(str(inv.id));
      setCharges(null);
      void list.reload();
    }
  }

  return (
    <>
      <Card title="Generate invoice from account">
        <div className="row">
          <Field label="Account id">
            <input value={accountId} onChange={(e) => setAccountId(e.target.value)} />
          </Field>
          <button className="secondary" disabled={!accountId.trim() || gen.busy} onClick={() => void viewCharges()}>
            View charges
          </button>
          <button disabled={!accountId.trim() || gen.busy} onClick={() => void generate()}>
            Generate invoice
          </button>
        </div>
        <ErrorBox error={gen.error} />
        <Success message={gen.message} />
        {charges && (
          <Table
            rows={charges}
            empty="No charges on this account."
            columns={[
              { key: "occurred_at", label: "Date" },
              { key: "tariff_code", label: "Tariff" },
              { key: "qty", label: "Qty" },
              { key: "unit_price", label: "Unit price" },
              { key: "amount", label: "Amount" },
            ]}
          />
        )}
      </Card>
      <Card
        title="Invoices"
        actions={
          <div className="row">
            <input placeholder="patient id" value={filter.patient_id} onChange={(e) => setFilter({ ...filter, patient_id: e.target.value })} />
            <select value={filter.status} onChange={(e) => setFilter({ ...filter, status: e.target.value })}>
              <option value="">any status</option>
              {["issued", "partially_paid", "paid"].map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </div>
        }
      >
        <Loading show={list.loading} />
        <ErrorBox error={list.error} />
        <Table
          rows={rows(list.data)}
          empty="No invoices."
          columns={[
            { key: "number", label: "Number" },
            { key: "patient_id", label: "Patient", render: (r) => <code>{fmt(r.patient_id)}</code> },
            { key: "type", label: "Type" },
            { key: "total", label: "Total" },
            { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
            { key: "open", label: "", render: (r) => <button onClick={() => setSelected(str(r.id))}>Open</button> },
          ]}
        />
      </Card>
      {selected && (
        <>
          <InvoiceDetail key={`d-${selected}`} id={selected} />
          <InvoiceActions key={`a-${selected}`} id={selected} onChange={() => void list.reload()} />
        </>
      )}
    </>
  );
}

function InvoiceActions({ id, onChange }: { id: string; onChange: () => void }) {
  const action = useAction();
  const [findings, setFindings] = useState<Row | null>(null);
  const [pay, setPay] = useState({ amount: "", method: "card" });

  async function precheck() {
    const r = await action.run(() => api<Row>("billing", "/v1/claims/precheck", { method: "POST", body: { invoice_id: id } }));
    if (r) setFindings(r);
  }

  async function payment() {
    await action.run(
      () =>
        api("billing", "/v1/payments", {
          method: "POST",
          body: { invoice_id: id, amount: pay.amount, method: pay.method },
          idempotent: true,
        }),
      "Payment recorded.",
    );
    setPay({ ...pay, amount: "" });
    onChange();
  }

  const list = findings ? asArr(findings.findings ?? findings.precheck_findings) : [];

  return (
    <Card title="Claim and payment">
      <div className="row">
        <button className="secondary" disabled={action.busy} onClick={() => void precheck()}>
          Run claim pre-check
        </button>
      </div>
      {findings && (
        <div>
          {list.length === 0 ? (
            <div className="alert ok">No findings — the claim is ready for submission approval.</div>
          ) : (
            <Table
              rows={list}
              columns={[
                { key: "code", label: "Rule" },
                { key: "message", label: "Finding" },
                { key: "missing_item", label: "Missing" },
              ]}
            />
          )}
          {findings.claim_id || findings.id ? (
            <p className="small muted">
              Claim {fmt(findings.claim_id ?? findings.id)} · <Badge value={findings.status} /> — submission requires approval in the
              approval queue.
            </p>
          ) : null}
        </div>
      )}
      <div className="row">
        <Field label="Amount">
          <input type="number" step="0.01" min="0" value={pay.amount} onChange={(e) => setPay({ ...pay, amount: e.target.value })} />
        </Field>
        <Field label="Method">
          <select value={pay.method} onChange={(e) => setPay({ ...pay, method: e.target.value })}>
            {["cash", "card", "insurance"].map((m) => (
              <option key={m}>{m}</option>
            ))}
          </select>
        </Field>
        <button disabled={action.busy || !pay.amount} onClick={() => void payment()}>
          Record payment
        </button>
      </div>
      <ErrorBox error={action.error} />
      <Success message={action.message} />
    </Card>
  );
}
