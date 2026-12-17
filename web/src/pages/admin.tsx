import { useCallback, useState } from "react";
import { api, rows, type Row } from "../api/client";
import { asArr, asObj, fmt, str, todayIso } from "../api/format";
import { useAction, useLoad } from "../api/useLoad";
import { AiNotice, Card, ErrorBox, Field, Loading, Success, Table } from "../components/ui";

export function OpsBrief() {
  const action = useAction();
  const [brief, setBrief] = useState<Row | null>(null);

  async function generate() {
    const r = await action.run(() => api<Row>("agents", "/v1/actions/ops-brief", { method: "POST", body: {} }));
    if (r) setBrief(asObj(r.brief ?? r.result ?? r));
  }

  const warnings: unknown[] = Array.isArray(brief?.warnings) ? (brief.warnings as unknown[]) : [];

  return (
    <Card
      title="Operations brief"
      actions={
        <button disabled={action.busy} onClick={() => void generate()}>
          {action.busy ? "Generating…" : "Generate now"}
        </button>
      }
    >
      <ErrorBox error={action.error} />
      {!brief && !action.busy && <p className="muted">Generate the brief to see occupancy, waits, stock and surge warnings.</p>}
      {brief && (
        <>
          <AiNotice />
          <h3>{fmt(brief.headline)}</h3>
          {warnings.length > 0 && (
            <div className="alert warn">
              <ul>
                {warnings.map((w, i) => (
                  <li key={i}>{typeof w === "string" ? w : fmt(asObj(w).message ?? w)}</li>
                ))}
              </ul>
            </div>
          )}
          {asArr(brief.sections).map((s, i) => (
            <div key={i}>
              <h4>{fmt(s.title)}</h4>
              {s.narrative || s.text ? <p>{fmt(s.narrative ?? s.text)}</p> : null}
              <Table
                rows={asArr(s.figures)}
                columns={[
                  { key: "label", label: "Figure" },
                  { key: "value", label: "Value" },
                  { key: "source", label: "Source", render: (r) => <code className="small">{fmt(r.source)}</code> },
                ]}
              />
            </div>
          ))}
        </>
      )}
    </Card>
  );
}

export function DoctorsSlots() {
  const [department, setDepartment] = useState("");
  const depLoader = useCallback(() => api("doctors", "/v1/departments"), []);
  const deps = useLoad(depLoader);
  const docLoader = useCallback(() => api("doctors", "/v1/doctors", { query: { department, page_size: 100 } }), [department]);
  const docs = useLoad(docLoader);
  const action = useAction();
  const [gen, setGen] = useState({ doctor_id: "", from_date: todayIso(), to_date: todayIso() });

  return (
    <>
      <Card
        title="Doctors"
        actions={
          <select value={department} onChange={(e) => setDepartment(e.target.value)}>
            <option value="">All departments</option>
            {rows(deps.data).map((d) => (
              <option key={str(d.code)} value={str(d.code)}>
                {fmt(d.name)}
              </option>
            ))}
          </select>
        }
      >
        <Loading show={docs.loading} />
        <ErrorBox error={docs.error ?? deps.error} />
        <Table
          rows={rows(docs.data)}
          columns={[
            { key: "name", label: "Name" },
            { key: "specialty", label: "Specialty" },
            { key: "department_id", label: "Department", render: (r) => fmt(r.department_code ?? r.department_id) },
            { key: "consultation_fee", label: "Fee" },
            { key: "is_active", label: "Active" },
            {
              key: "pick",
              label: "",
              render: (r) => (
                <button className="secondary" onClick={() => setGen({ ...gen, doctor_id: str(r.id) })}>
                  Select
                </button>
              ),
            },
          ]}
        />
      </Card>
      <Card title="Generate slots from weekly schedule">
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            void action.run(
              () => api("doctors", "/v1/slots/generate", { method: "POST", body: gen, idempotent: true }),
              "Slots generated (idempotent: re-running does not duplicate).",
            );
          }}
        >
          <Field label="Doctor id">
            <input value={gen.doctor_id} onChange={(e) => setGen({ ...gen, doctor_id: e.target.value })} required />
          </Field>
          <Field label="From">
            <input type="date" value={gen.from_date} onChange={(e) => setGen({ ...gen, from_date: e.target.value })} required />
          </Field>
          <Field label="To">
            <input type="date" value={gen.to_date} onChange={(e) => setGen({ ...gen, to_date: e.target.value })} required />
          </Field>
          <button disabled={action.busy}>Generate</button>
        </form>
        <ErrorBox error={action.error} />
        <Success message={action.message} />
      </Card>
    </>
  );
}
