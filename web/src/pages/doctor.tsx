import { useCallback, useState, type FormEvent } from "react";
import { api, rows, type Row } from "../api/client";
import { asArr, asObj, fmt, str } from "../api/format";
import { useAction, useLoad } from "../api/useLoad";
import { AllergyBanner } from "../components/AllergyBanner";
import { Badge, Card, ErrorBox, Field, Loading, Success, Table } from "../components/ui";

const NOTE_KINDS = ["complaint", "findings", "diagnosis", "plan"];
const LAB_TESTS = ["HB", "K", "NA", "GLU", "CREAT", "WBC", "PLT", "TROP"];
const VITALS = ["bp_sys", "bp_dia", "pulse", "temp_c", "spo2", "resp_rate", "weight_kg"];

interface Item {
  drug_id: string;
  dose: string;
  unit: string;
  frequency: string;
  days: string;
  route: string;
}
const EMPTY_ITEM: Item = { drug_id: "", dose: "", unit: "mg", frequency: "", days: "", route: "oral" };

export function EncounterView() {
  const [encInput, setEncInput] = useState("");
  const [patientInput, setPatientInput] = useState("");
  const [encounterId, setEncounterId] = useState<string | null>(null);
  const [patientId, setPatientId] = useState<string | null>(null);
  const listLoader = useCallback(
    () => (patientId ? api("emr", `/v1/patients/${patientId}/encounters`) : Promise.resolve(null)),
    [patientId],
  );
  const list = useLoad(listLoader);

  return (
    <>
      <Card title="Find encounter">
        <div className="row">
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault();
              setEncounterId(encInput.trim());
            }}
          >
            <Field label="Encounter id">
              <input value={encInput} onChange={(e) => setEncInput(e.target.value)} required />
            </Field>
            <button>Open</button>
          </form>
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault();
              setPatientId(patientInput.trim());
            }}
          >
            <Field label="or patient id">
              <input value={patientInput} onChange={(e) => setPatientInput(e.target.value)} required />
            </Field>
            <button className="secondary">List encounters</button>
          </form>
        </div>
        <Loading show={list.loading} />
        <ErrorBox error={list.error} />
        {patientId && list.data !== null && (
          <Table
            rows={rows(list.data)}
            columns={[
              { key: "opened_at", label: "Opened" },
              { key: "type", label: "Type" },
              { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
              { key: "open", label: "", render: (r) => <button onClick={() => setEncounterId(str(r.id))}>Open</button> },
            ]}
          />
        )}
      </Card>
      {encounterId && <Encounter key={encounterId} id={encounterId} />}
    </>
  );
}

function Encounter({ id }: { id: string }) {
  const loader = useCallback(() => api<Row>("emr", `/v1/encounters/${id}`), [id]);
  const enc = useLoad(loader);
  const action = useAction();
  const [note, setNote] = useState({ kind: "complaint", text: "" });
  const [tests, setTests] = useState<string[]>([]);
  const [items, setItems] = useState<Item[]>([{ ...EMPTY_ITEM }]);
  const [history, setHistory] = useState<string | null>(null);

  const e = enc.data ?? {};
  const open = e.status !== "closed";
  const reload = () => void enc.reload();

  async function addNote(ev: FormEvent) {
    ev.preventDefault();
    const ok = await action.run(
      () => api("emr", `/v1/encounters/${id}/notes`, { method: "POST", body: note }),
      "Note saved.",
    );
    if (ok !== undefined) setNote({ ...note, text: "" });
    reload();
  }

  async function amend(n: Row) {
    const text = window.prompt("Amended text:", str(n.text ?? asObj(asArr(n.versions).at(-1)).text));
    if (text === null) return;
    const reason = window.prompt("Reason for the amendment (required):");
    if (!reason) return;
    await action.run(
      () => api("emr", `/v1/notes/${str(n.id)}`, { method: "PUT", body: { text, amend_reason: reason } }),
      "Note amended (previous version kept in history).",
    );
    reload();
  }

  async function order(ev: FormEvent) {
    ev.preventDefault();
    await action.run(
      () => api("emr", `/v1/encounters/${id}/orders`, { method: "POST", body: { tests }, idempotent: true }),
      "Lab tests ordered.",
    );
    setTests([]);
    reload();
  }

  async function prescribe(ev: FormEvent) {
    ev.preventDefault();
    const body = {
      encounter_id: id,
      items: items
        .filter((i) => i.drug_id.trim())
        .map((i) => ({ ...i, dose: Number(i.dose), days: Number(i.days) })),
    };
    await action.run(
      () => api("emr", "/v1/prescriptions", { method: "POST", body, idempotent: true }),
      "Prescription issued. It goes to the pharmacy for safety checks.",
    );
    setItems([{ ...EMPTY_ITEM }]);
    reload();
  }

  async function close() {
    if (!window.confirm("Close this encounter?")) return;
    await action.run(() => api("emr", `/v1/encounters/${id}/close`, { method: "POST" }), "Encounter closed.");
    reload();
  }

  async function dischargeSummary() {
    await action.run(
      () => api("agents", "/v1/actions/discharge-summary", { method: "POST", body: { encounter_id: id } }),
      "Discharge summary requested. The AI draft will appear in your approval queue.",
    );
  }

  const setItem = (i: number, k: keyof Item, v: string) =>
    setItems(items.map((it, j) => (j === i ? { ...it, [k]: v } : it)));

  return (
    <>
      <Loading show={enc.loading} />
      <ErrorBox error={enc.error} />
      {enc.data && (
        <>
          <AllergyBanner allergies={asArr(e.allergies)} />
          <Card
            title={`Encounter ${id}`}
            actions={
              <div className="row">
                <button className="secondary" onClick={() => void dischargeSummary()} disabled={action.busy}>
                  Request discharge summary
                </button>
                <button className="danger" onClick={() => void close()} disabled={!open || action.busy}>
                  Close encounter
                </button>
              </div>
            }
          >
            <p>
              Patient <code>{fmt(e.patient_id)}</code> · {fmt(e.type)} · opened {fmt(e.opened_at)} · <Badge value={e.status} />
            </p>
            <ErrorBox error={action.error} />
            <Success message={action.message} />
          </Card>

          <Card title="Vitals">
            <Table rows={asArr(e.vitals)} columns={[{ key: "recorded_at", label: "Time" }, ...VITALS.map((k) => ({ key: k, label: k }))]} />
          </Card>

          <Card title="Notes">
            {asArr(e.notes).map((n) => {
              const versions = asArr(n.versions);
              const current = str(n.text ?? asObj(versions.at(-1)).text);
              return (
                <div key={str(n.id)} className="note">
                  <div className="row">
                    <strong>{fmt(n.kind)}</strong>
                    <span className="small muted">v{fmt(n.current_version)}</span>
                    <button className="link" onClick={() => void amend(n)} disabled={!open}>
                      Amend
                    </button>
                    {versions.length > 1 && (
                      <button className="link" onClick={() => setHistory(history === str(n.id) ? null : str(n.id))}>
                        History
                      </button>
                    )}
                  </div>
                  <p>{current}</p>
                  {history === str(n.id) && (
                    <ol className="small">
                      {versions.map((v, i) => (
                        <li key={i}>
                          v{fmt(v.version)} · {fmt(v.created_at)} · {fmt(v.author_id)}
                          {v.amend_reason ? ` · reason: ${fmt(v.amend_reason)}` : ""}
                          <div className="muted">{fmt(v.text)}</div>
                        </li>
                      ))}
                    </ol>
                  )}
                </div>
              );
            })}
            {open && (
              <form onSubmit={addNote}>
                <div className="row">
                  <Field label="Kind">
                    <select value={note.kind} onChange={(ev) => setNote({ ...note, kind: ev.target.value })}>
                      {NOTE_KINDS.map((k) => (
                        <option key={k}>{k}</option>
                      ))}
                    </select>
                  </Field>
                </div>
                <Field label="Text">
                  <textarea rows={3} value={note.text} onChange={(ev) => setNote({ ...note, text: ev.target.value })} required />
                </Field>
                <button disabled={action.busy}>Add note</button>
              </form>
            )}
          </Card>

          <Card title="Lab orders">
            <Table
              rows={asArr(e.lab_orders ?? e.orders)}
              columns={[
                { key: "tests", label: "Tests" },
                { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
                { key: "id", label: "Order id", render: (r) => <code>{fmt(r.id)}</code> },
              ]}
            />
            {open && (
              <form onSubmit={order}>
                <div className="row">
                  {LAB_TESTS.map((t) => (
                    <label key={t} className="check">
                      <input
                        type="checkbox"
                        checked={tests.includes(t)}
                        onChange={(ev) => setTests(ev.target.checked ? [...tests, t] : tests.filter((x) => x !== t))}
                      />
                      {t}
                    </label>
                  ))}
                </div>
                <button disabled={action.busy || tests.length === 0}>Order tests</button>
              </form>
            )}
          </Card>

          <Card title="Prescriptions">
            <Table
              rows={asArr(e.prescriptions)}
              columns={[
                { key: "id", label: "Prescription", render: (r) => <code>{fmt(r.id)}</code> },
                { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
                { key: "items", label: "Items", render: (r) => asArr(r.items).map((i) => `${fmt(i.drug_name ?? i.drug_id)} ${fmt(i.dose)}${fmt(i.unit)}`).join("; ") },
              ]}
            />
            {open && (
              <form onSubmit={prescribe}>
                {items.map((it, i) => (
                  <div className="row" key={i}>
                    {(Object.keys(EMPTY_ITEM) as (keyof Item)[]).map((k) => (
                      <Field key={k} label={k.replace(/_/g, " ")}>
                        <input
                          value={it[k]}
                          type={k === "dose" || k === "days" ? "number" : "text"}
                          step="any"
                          onChange={(ev) => setItem(i, k, ev.target.value)}
                          required={k !== "route"}
                        />
                      </Field>
                    ))}
                  </div>
                ))}
                <div className="row">
                  <button type="button" className="secondary" onClick={() => setItems([...items, { ...EMPTY_ITEM }])}>
                    Add item
                  </button>
                  <button disabled={action.busy}>Prescribe</button>
                </div>
              </form>
            )}
          </Card>
        </>
      )}
    </>
  );
}

export function CriticalAlerts() {
  const [status, setStatus] = useState("sent");
  const loader = useCallback(() => api("lab", "/v1/lab/critical-alerts", { query: { status } }), [status]);
  const list = useLoad(loader);
  const action = useAction();

  async function ack(r: Row) {
    await action.run(
      () => api("lab", `/v1/lab/critical-alerts/${str(r.id)}/acknowledge`, { method: "POST" }),
      "Alert acknowledged.",
    );
    void list.reload();
  }

  return (
    <Card
      title="Critical lab alerts"
      actions={
        <div className="row">
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            {["sent", "late", "acknowledged"].map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
          <button className="secondary" onClick={() => void list.reload()}>
            Refresh
          </button>
        </div>
      }
    >
      <p className="small muted">Acknowledge critical values within 5 minutes.</p>
      <Loading show={list.loading} />
      <ErrorBox error={list.error} />
      <ErrorBox error={action.error} />
      <Success message={action.message} />
      <Table
        rows={rows(list.data)}
        empty="No alerts."
        columns={[
          { key: "detected_at", label: "Detected" },
          { key: "test_code", label: "Test" },
          { key: "value", label: "Value" },
          { key: "flag", label: "Flag", render: (r) => <Badge value={r.flag} /> },
          { key: "order_id", label: "Order", render: (r) => <code>{fmt(r.order_id)}</code> },
          { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
          {
            key: "ack",
            label: "",
            render: (r) =>
              r.status !== "acknowledged" ? (
                <button disabled={action.busy} onClick={() => void ack(r)}>
                  Acknowledge
                </button>
              ) : null,
          },
        ]}
      />
    </Card>
  );
}
