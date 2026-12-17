import { useCallback, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { ApiError, api, rows, type Row } from "../api/client";
import { fmt, str, todayIso } from "../api/format";
import { useAction, useLoad } from "../api/useLoad";
import { Badge, Card, ErrorBox, Field, Loading, Success, Table } from "../components/ui";

const CONSENTS = ["treatment", "data_processing", "ai_assistance", "reminders"] as const;
type Consent = (typeof CONSENTS)[number];

const EMPTY = {
  first_name: "",
  last_name: "",
  dob: "",
  sex: "female",
  phone: "",
  email: "",
  address: "",
  insurance_provider: "",
  insurance_id: "",
  preferred_language: "en",
  reminder_channel: "sms",
};

function duplicateId(err: unknown): string | null {
  if (!(err instanceof ApiError) || err.code !== "PATIENT_DUPLICATE") return null;
  const fromBody = err.body.patient_id ?? err.body.existing_patient_id;
  const fromDetails = err.details.find((d) => d.patient_id || d.field === "patient_id");
  return str(fromBody ?? fromDetails?.patient_id ?? fromDetails?.issue) || "(see details)";
}

export function RegisterPatient() {
  const [form, setForm] = useState({ ...EMPTY });
  const [consents, setConsents] = useState<Record<Consent, boolean>>({
    treatment: true,
    data_processing: true,
    ai_assistance: false,
    reminders: true,
  });
  const action = useAction();
  const [created, setCreated] = useState<Row | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setCreated(null);
    if (!consents.treatment || !consents.data_processing) {
      action.setError(new Error("The treatment and data processing consents are required."));
      return;
    }
    const body: Record<string, unknown> = {
      ...Object.fromEntries(Object.entries(form).filter(([, v]) => v !== "")),
      consents: CONSENTS.map((type) => ({ type, granted: consents[type] })),
    };
    const res = await action.run(
      () => api<Row>("patients", "/v1/patients", { method: "POST", body, idempotent: true }),
      "Patient registered.",
    );
    if (res) {
      setCreated(res);
      setForm({ ...EMPTY });
    }
  }

  const dup = duplicateId(action.error);
  const set = (k: keyof typeof EMPTY) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });

  return (
    <Card title="Register patient">
      <form onSubmit={submit}>
        <div className="grid">
          <Field label="First name">
            <input value={form.first_name} onChange={set("first_name")} required />
          </Field>
          <Field label="Last name">
            <input value={form.last_name} onChange={set("last_name")} required />
          </Field>
          <Field label="Date of birth">
            <input type="date" value={form.dob} onChange={set("dob")} required />
          </Field>
          <Field label="Sex">
            <select value={form.sex} onChange={set("sex")}>
              <option>female</option>
              <option>male</option>
              <option>other</option>
            </select>
          </Field>
          <Field label="Phone">
            <input value={form.phone} onChange={set("phone")} required placeholder="+15550100" />
          </Field>
          <Field label="Email">
            <input type="email" value={form.email} onChange={set("email")} />
          </Field>
          <Field label="Address">
            <input value={form.address} onChange={set("address")} />
          </Field>
          <Field label="Insurance provider">
            <input value={form.insurance_provider} onChange={set("insurance_provider")} />
          </Field>
          <Field label="Insurance id">
            <input value={form.insurance_id} onChange={set("insurance_id")} />
          </Field>
          <Field label="Preferred language">
            <input value={form.preferred_language} onChange={set("preferred_language")} />
          </Field>
          <Field label="Reminder channel">
            <select value={form.reminder_channel} onChange={set("reminder_channel")}>
              <option>sms</option>
              <option>email</option>
            </select>
          </Field>
        </div>
        <fieldset>
          <legend>Consents</legend>
          {CONSENTS.map((c) => (
            <label key={c} className="check">
              <input
                type="checkbox"
                checked={consents[c]}
                onChange={(e) => setConsents({ ...consents, [c]: e.target.checked })}
              />
              {c.replace(/_/g, " ")}
              {(c === "treatment" || c === "data_processing") && " (required)"}
            </label>
          ))}
        </fieldset>
        <button disabled={action.busy}>Register</button>
      </form>
      {dup ? (
        <div className="alert warn">
          <strong>This patient is already registered.</strong> Existing patient id: <code>{dup}</code>. Use the
          existing record instead of creating a duplicate. <Link to="/patients">Search patients</Link>
        </div>
      ) : (
        <ErrorBox error={action.error} />
      )}
      <Success message={action.message} />
      {created && (
        <p>
          New patient <strong>{fmt(created.mrn)}</strong> — id <code>{fmt(created.id)}</code>
        </p>
      )}
    </Card>
  );
}

export function SearchPatients() {
  const [q, setQ] = useState({ query: "", dob: "", phone: "" });
  const [params, setParams] = useState<Record<string, string | number> | null>(null);
  const loader = useCallback(
    () => (params ? api("patients", "/v1/patients", { query: params }) : Promise.resolve(null)),
    [params],
  );
  const res = useLoad(loader);
  const data = (res.data ?? {}) as Row;
  const page = Number(params?.page ?? 1);
  const total = Number(data.total ?? 0);
  const pageSize = Number(data.page_size ?? 20);

  return (
    <Card title="Search patients">
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          setParams({ ...q, page: 1, page_size: 20 });
        }}
      >
        <Field label="Name / MRN">
          <input value={q.query} onChange={(e) => setQ({ ...q, query: e.target.value })} />
        </Field>
        <Field label="Date of birth">
          <input type="date" value={q.dob} onChange={(e) => setQ({ ...q, dob: e.target.value })} />
        </Field>
        <Field label="Phone">
          <input value={q.phone} onChange={(e) => setQ({ ...q, phone: e.target.value })} />
        </Field>
        <button>Search</button>
      </form>
      <Loading show={res.loading} />
      <ErrorBox error={res.error} />
      {params && (
        <>
          <Table
            rows={rows(res.data)}
            empty="No matching patients."
            columns={[
              { key: "mrn", label: "MRN" },
              { key: "name", label: "Name", render: (r) => `${fmt(r.first_name)} ${fmt(r.last_name)}` },
              { key: "dob", label: "DOB" },
              { key: "sex", label: "Sex" },
              { key: "phone", label: "Phone" },
              { key: "id", label: "Patient id", render: (r) => <code>{fmt(r.id)}</code> },
            ]}
          />
          {total > pageSize && (
            <div className="row">
              <button className="secondary" disabled={page <= 1} onClick={() => setParams({ ...params, page: page - 1 })}>
                Previous
              </button>
              <span className="small">
                Page {page} of {Math.ceil(total / pageSize)}
              </span>
              <button
                className="secondary"
                disabled={page * pageSize >= total}
                onClick={() => setParams({ ...params, page: page + 1 })}
              >
                Next
              </button>
            </div>
          )}
        </>
      )}
    </Card>
  );
}

export function CheckIn() {
  const depLoader = useCallback(() => api("doctors", "/v1/departments"), []);
  const deps = useLoad(depLoader);
  const [walkIn, setWalkIn] = useState({ patient_id: "", department_id: "", doctor_id: "" });
  const [apptId, setApptId] = useState("");
  const action = useAction();
  const [result, setResult] = useState<Row | null>(null);

  return (
    <>
      <Card title="Check in a booked appointment">
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            void action
              .run(
                () => api<Row>("appointments", `/v1/appointments/${apptId.trim()}/checkin`, { method: "POST" }),
                "Patient checked in. An encounter will be opened.",
              )
              .then((r) => r && setResult(r));
          }}
        >
          <Field label="Appointment id">
            <input value={apptId} onChange={(e) => setApptId(e.target.value)} required />
          </Field>
          <button disabled={action.busy}>Check in</button>
        </form>
      </Card>
      <Card title="Walk-in">
        <ErrorBox error={deps.error} />
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            const body: Row = { patient_id: walkIn.patient_id.trim(), department_id: walkIn.department_id };
            if (walkIn.doctor_id.trim()) body.doctor_id = walkIn.doctor_id.trim();
            void action
              .run(
                () => api<Row>("appointments", "/v1/appointments/walk-in", { method: "POST", body, idempotent: true }),
                "Walk-in registered and checked in.",
              )
              .then((r) => r && setResult(r));
          }}
        >
          <Field label="Patient id">
            <input value={walkIn.patient_id} onChange={(e) => setWalkIn({ ...walkIn, patient_id: e.target.value })} required />
          </Field>
          <Field label="Department">
            <select
              value={walkIn.department_id}
              onChange={(e) => setWalkIn({ ...walkIn, department_id: e.target.value })}
              required
            >
              <option value="">Select…</option>
              {rows(deps.data).map((d) => (
                <option key={str(d.id)} value={str(d.id)}>
                  {fmt(d.name)} ({fmt(d.code)})
                </option>
              ))}
            </select>
          </Field>
          <Field label="Doctor id (optional)">
            <input value={walkIn.doctor_id} onChange={(e) => setWalkIn({ ...walkIn, doctor_id: e.target.value })} />
          </Field>
          <button disabled={action.busy}>Register walk-in</button>
        </form>
      </Card>
      <ErrorBox error={action.error} />
      <Success message={action.message} />
      {result && (
        <p>
          Appointment <strong>{fmt(result.code)}</strong> · status <Badge value={result.status} />
        </p>
      )}
    </>
  );
}

export function TodaysAppointments() {
  const [date, setDate] = useState(todayIso());
  const loader = useCallback(() => api("appointments", "/v1/appointments", { query: { date } }), [date]);
  const list = useLoad(loader);
  const action = useAction();

  async function act(r: Row, op: "checkin" | "no-show") {
    await action.run(
      () => api("appointments", `/v1/appointments/${str(r.id)}/${op}`, { method: "POST" }),
      op === "checkin" ? "Checked in." : "Marked as no-show.",
    );
    void list.reload();
  }

  return (
    <Card
      title="Appointments"
      actions={
        <div className="row">
          <input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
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
        empty="No appointments for this date."
        columns={[
          { key: "code", label: "Code" },
          { key: "slot_start", label: "Time" },
          { key: "patient_id", label: "Patient", render: (r) => fmt(r.patient_name ?? r.patient_id) },
          { key: "doctor_id", label: "Doctor", render: (r) => fmt(r.doctor_name ?? r.doctor_id) },
          { key: "type", label: "Type" },
          { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
          {
            key: "actions",
            label: "",
            render: (r) =>
              r.status === "booked" ? (
                <div className="row">
                  <button disabled={action.busy} onClick={() => void act(r, "checkin")}>
                    Check in
                  </button>
                  <button className="secondary" disabled={action.busy} onClick={() => void act(r, "no-show")}>
                    No-show
                  </button>
                </div>
              ) : null,
          },
        ]}
      />
    </Card>
  );
}
