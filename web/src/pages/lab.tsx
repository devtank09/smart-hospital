import { useCallback, useState, type FormEvent } from "react";
import { api, rows, type Row } from "../api/client";
import { asArr, fmt, str } from "../api/format";
import { useAction, useLoad } from "../api/useLoad";
import { Badge, Card, ErrorBox, Field, Loading, Success, Table } from "../components/ui";

const STATUSES = ["ordered", "sample_collected", "in_progress", "resulted"];

export function LabQueue() {
  const [status, setStatus] = useState("ordered");
  const loader = useCallback(() => api("lab", "/v1/lab/orders", { query: { status } }), [status]);
  const list = useLoad(loader);
  const action = useAction();
  const [selected, setSelected] = useState<Row | null>(null);

  async function setOrderStatus(r: Row, s: string) {
    await action.run(() => api("lab", `/v1/lab/orders/${str(r.id)}/status`, { method: "PUT", body: { status: s } }), "Status updated.");
    void list.reload();
  }

  return (
    <>
      <Card
        title="Lab work queue"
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
        <ErrorBox error={action.error} />
        <Success message={action.message} />
        <Table
          rows={rows(list.data)}
          empty="Queue is empty."
          columns={[
            { key: "ordered_at", label: "Ordered" },
            { key: "tests", label: "Tests" },
            { key: "patient_id", label: "Patient", render: (r) => fmt(r.patient_name ?? r.patient_id) },
            { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
            {
              key: "actions",
              label: "",
              render: (r) => (
                <div className="row">
                  {r.status === "ordered" && (
                    <button className="secondary" onClick={() => void setOrderStatus(r, "sample_collected")}>
                      Sample collected
                    </button>
                  )}
                  {r.status === "sample_collected" && (
                    <button className="secondary" onClick={() => void setOrderStatus(r, "in_progress")}>
                      Start
                    </button>
                  )}
                  {r.status !== "resulted" && <button onClick={() => setSelected(r)}>Enter results</button>}
                </div>
              ),
            },
          ]}
        />
      </Card>
      {selected && (
        <ResultEntry
          key={str(selected.id)}
          order={selected}
          onDone={() => {
            void list.reload();
          }}
        />
      )}
    </>
  );
}

function ResultEntry({ order, onDone }: { order: Row; onDone: () => void }) {
  const tests = Array.isArray(order.tests) ? (order.tests as string[]) : [];
  const [values, setValues] = useState<Record<string, string>>({});
  const action = useAction();
  const [result, setResult] = useState<Row | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const body = {
      results: tests.filter((t) => values[t] !== undefined && values[t] !== "").map((t) => ({ test_code: t, value: Number(values[t]) })),
    };
    const r = await action.run(
      () => api<Row>("lab", `/v1/lab/orders/${str(order.id)}/results`, { method: "POST", body, idempotent: true }),
      "Results saved.",
    );
    if (r) {
      setResult(r);
      onDone();
    }
  }

  const flagged = result ? asArr(result.results ?? result.items) : [];
  const critical = flagged.some((r) => String(r.flag).startsWith("critical"));

  return (
    <Card title={`Results for order ${str(order.id)}`}>
      <form onSubmit={submit}>
        <div className="grid">
          {tests.map((t) => (
            <Field key={t} label={t}>
              <input type="number" step="any" value={values[t] ?? ""} onChange={(e) => setValues({ ...values, [t]: e.target.value })} required />
            </Field>
          ))}
        </div>
        <button disabled={action.busy || result !== null}>Submit results</button>
      </form>
      <ErrorBox error={action.error} />
      <Success message={action.message} />
      {result && (
        <>
          {critical && <div className="alert error">Critical value detected — the ordering doctor is being alerted.</div>}
          <Table
            rows={flagged}
            columns={[
              { key: "test_code", label: "Test" },
              { key: "value", label: "Value" },
              { key: "unit", label: "Unit" },
              { key: "flag", label: "Flag", render: (r) => <Badge value={r.flag} /> },
            ]}
          />
        </>
      )}
    </Card>
  );
}
