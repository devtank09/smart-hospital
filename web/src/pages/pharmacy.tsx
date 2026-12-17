import { useCallback, useState } from "react";
import { api, rows, type Row } from "../api/client";
import { asArr, asObj, fmt, str } from "../api/format";
import { useAction, useLoad } from "../api/useLoad";
import { AiNotice, Badge, Card, Citations, ErrorBox, Field, Loading, Success, Table } from "../components/ui";

const STATUSES = ["awaiting_pharmacist", "pending_check", "approved", "overridden", "rejected", "dispensed"];

export function PharmacyQueue() {
  const [status, setStatus] = useState("awaiting_pharmacist");
  const loader = useCallback(() => api("pharmacy", "/v1/pharmacy/queue", { query: { status } }), [status]);
  const list = useLoad(loader);
  const [selected, setSelected] = useState<string | null>(null);

  return (
    <>
      <Card
        title="Verification queue"
        actions={
          <div className="row">
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              {STATUSES.map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
            <button className="secondary" onClick={() => void list.reload()}>
              Refresh
            </button>
          </div>
        }
      >
        <Loading show={list.loading} />
        <ErrorBox error={list.error} />
        <Table
          rows={rows(list.data)}
          empty="Queue is empty."
          columns={[
            { key: "received_at", label: "Received" },
            { key: "prescription_id", label: "Prescription", render: (r) => <code>{fmt(r.prescription_id)}</code> },
            { key: "items", label: "Items", render: (r) => asArr(r.items).length },
            { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
            { key: "open", label: "", render: (r) => <button onClick={() => setSelected(str(r.prescription_id))}>Review</button> },
          ]}
        />
      </Card>
      {selected && <QueueDetail key={selected} id={selected} onDone={() => void list.reload()} />}
    </>
  );
}

function QueueDetail({ id, onDone }: { id: string; onDone: () => void }) {
  const loader = useCallback(() => api<Row>("pharmacy", `/v1/pharmacy/queue/${id}`), [id]);
  const q = useLoad(loader);
  const action = useAction();
  const [decision, setDecision] = useState("approve");
  const [reason, setReason] = useState("");

  const d = q.data ?? {};
  const checks = asArr(d.safety_checks);
  const warnings = asArr(d.warnings).length
    ? asArr(d.warnings)
    : checks.flatMap((c) => asArr(c.warnings));
  const canDispense = d.status === "approved" || d.status === "overridden";

  async function decide() {
    if (decision !== "approve" && !reason.trim()) {
      action.setError(new Error("A reason is required for override or reject."));
      return;
    }
    await action.run(
      () =>
        api("pharmacy", `/v1/pharmacy/queue/${id}/decision`, {
          method: "POST",
          body: { decision, ...(reason.trim() ? { reason: reason.trim() } : {}) },
        }),
      "Decision recorded.",
    );
    void q.reload();
    onDone();
  }

  async function dispense() {
    await action.run(
      () => api("pharmacy", "/v1/dispense", { method: "POST", body: { prescription_id: id }, idempotent: true }),
      "Medication dispensed.",
    );
    void q.reload();
    onDone();
  }

  return (
    <Card title={`Prescription ${id}`}>
      <Loading show={q.loading} />
      <ErrorBox error={q.error} />
      {q.data && (
        <>
          <p>
            Patient <code>{fmt(d.patient_id)}</code> · <Badge value={d.status} />
          </p>
          <Table
            rows={asArr(d.items)}
            columns={[
              { key: "drug_id", label: "Drug", render: (r) => fmt(r.drug_name ?? r.name ?? r.drug_id) },
              { key: "dose", label: "Dose", render: (r) => `${fmt(r.dose)} ${fmt(r.unit)}` },
              { key: "frequency", label: "Frequency" },
              { key: "days", label: "Days" },
              { key: "route", label: "Route" },
            ]}
          />
          <h3>Safety warnings</h3>
          {warnings.length === 0 ? (
            <p className="muted">No warnings{d.status === "pending_check" ? " yet (checks running)" : ""}.</p>
          ) : (
            <>
              <AiNotice />
              <ul className="warnings">
                {warnings.map((w, i) => (
                  <li key={i} className={`sev-${str(w.severity)}`}>
                    <Badge value={w.severity} /> <strong>{fmt(w.type)}</strong>: {fmt(w.message)}
                    <Citations items={w.source ? [asObj(w.source)] : []} />
                  </li>
                ))}
              </ul>
            </>
          )}
          {d.status === "awaiting_pharmacist" && (
            <div className="row">
              <Field label="Decision">
                <select value={decision} onChange={(e) => setDecision(e.target.value)}>
                  <option value="approve">approve</option>
                  <option value="override">override (warnings acknowledged)</option>
                  <option value="reject">reject</option>
                </select>
              </Field>
              <Field label={`Reason${decision === "approve" ? " (optional)" : " (required)"}`}>
                <input value={reason} onChange={(e) => setReason(e.target.value)} required={decision !== "approve"} />
              </Field>
              <button disabled={action.busy} onClick={() => void decide()}>
                Record decision
              </button>
            </div>
          )}
          {canDispense && (
            <button disabled={action.busy} onClick={() => void dispense()}>
              Dispense
            </button>
          )}
          <ErrorBox error={action.error} />
          <Success message={action.message} />
        </>
      )}
    </Card>
  );
}

export function Stock() {
  const [below, setBelow] = useState(true);
  const loader = useCallback(() => api("pharmacy", "/v1/stock", { query: { below_reorder: below } }), [below]);
  const list = useLoad(loader);
  return (
    <Card
      title="Stock"
      actions={
        <label className="check">
          <input type="checkbox" checked={below} onChange={(e) => setBelow(e.target.checked)} /> Below reorder level only
        </label>
      }
    >
      <Loading show={list.loading} />
      <ErrorBox error={list.error} />
      <Table
        rows={rows(list.data)}
        columns={[
          { key: "code", label: "Code" },
          { key: "name", label: "Drug", render: (r) => fmt(r.name ?? r.drug_name ?? r.drug_id) },
          { key: "category", label: "Category" },
          {
            key: "quantity",
            label: "Quantity",
            render: (r) => (
              <span className={Number(r.quantity) <= Number(r.reorder_level) ? "text-danger" : ""}>{fmt(r.quantity)}</span>
            ),
          },
          { key: "reorder_level", label: "Reorder level" },
        ]}
      />
    </Card>
  );
}
