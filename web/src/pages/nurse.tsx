import { useCallback, useState, type FormEvent } from "react";
import { api, rows, type Row } from "../api/client";
import { asArr, fmt, str } from "../api/format";
import { useAction, useLoad } from "../api/useLoad";
import { useAuth } from "../auth/context";
import { AllergyBanner } from "../components/AllergyBanner";
import { Chat } from "../components/Chat";
import { Badge, Card, ErrorBox, Field, Loading, Success, Table } from "../components/ui";

const VITALS = ["bp_sys", "bp_dia", "pulse", "temp_c", "spo2", "resp_rate", "weight_kg"] as const;

export function RecordVitals() {
  const [encounterId, setEncounterId] = useState("");
  const [loadedId, setLoadedId] = useState<string | null>(null);
  const loader = useCallback(
    () => (loadedId ? api<Row>("emr", `/v1/encounters/${loadedId}`) : Promise.resolve(null)),
    [loadedId],
  );
  const enc = useLoad(loader);
  const [v, setV] = useState<Record<string, string>>({});
  const action = useAction();

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!loadedId) return;
    const body = Object.fromEntries(
      Object.entries(v)
        .filter(([, val]) => val !== "")
        .map(([k, val]) => [k, Number(val)]),
    );
    await action.run(() => api("emr", `/v1/encounters/${loadedId}/vitals`, { method: "POST", body }), "Vitals recorded.");
    setV({});
    void enc.reload();
  }

  return (
    <Card title="Record vitals">
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          setLoadedId(encounterId.trim());
        }}
      >
        <Field label="Encounter id">
          <input value={encounterId} onChange={(e) => setEncounterId(e.target.value)} required />
        </Field>
        <button className="secondary">Load encounter</button>
      </form>
      <Loading show={enc.loading} />
      <ErrorBox error={enc.error} />
      {enc.data && (
        <>
          <AllergyBanner allergies={asArr(enc.data.allergies)} />
          <p className="small">
            Patient <code>{fmt(enc.data.patient_id)}</code> · {fmt(enc.data.type)} · <Badge value={enc.data.status} />
          </p>
          <form onSubmit={submit}>
            <div className="grid">
              {VITALS.map((k) => (
                <Field key={k} label={k.replace(/_/g, " ")}>
                  <input type="number" step="any" value={v[k] ?? ""} onChange={(e) => setV({ ...v, [k]: e.target.value })} />
                </Field>
              ))}
            </div>
            <button disabled={action.busy}>Save vitals</button>
          </form>
          <ErrorBox error={action.error} />
          <Success message={action.message} />
          <h3>Recorded vitals</h3>
          <Table rows={asArr(enc.data.vitals)} columns={[{ key: "recorded_at", label: "Time" }, ...VITALS.map((k) => ({ key: k, label: k }))]} />
        </>
      )}
    </Card>
  );
}

export function TriageAssistant() {
  return (
    <Chat
      title="Triage assistant"
      placeholder="Describe the symptoms (e.g. 45-year-old with fever and cough for 3 days)"
      contextFields={["patient_id", "encounter_id"]}
    />
  );
}

export function BedsWards() {
  const { claims } = useAuth();
  const canWrite = claims?.role === "nurse" || claims?.role === "doctor" || claims?.role === "admin";
  const occLoader = useCallback(() => api("beds", "/v1/occupancy"), []);
  const occ = useLoad(occLoader);
  const wardLoader = useCallback(() => api("beds", "/v1/wards"), []);
  const wards = useLoad(wardLoader);
  const [ward, setWard] = useState("");
  const bedLoader = useCallback(() => api("beds", "/v1/beds", { query: { ward } }), [ward]);
  const beds = useLoad(bedLoader);
  const action = useAction();
  const [admit, setAdmit] = useState({ patient_id: "", bed_id: "", admitting_doctor_id: "" });

  const refresh = () => {
    void beds.reload();
    void occ.reload();
  };

  async function transfer(b: Row) {
    const to = window.prompt("Transfer to bed id:");
    if (!to) return;
    await action.run(
      () => api("beds", `/v1/admissions/${str(b.current_admission_id)}/transfer`, { method: "POST", body: { to_bed_id: to.trim() } }),
      "Patient transferred.",
    );
    refresh();
  }

  async function discharge(b: Row) {
    if (!window.confirm("Discharge this patient?")) return;
    await action.run(
      () => api("beds", `/v1/admissions/${str(b.current_admission_id)}/discharge`, { method: "POST" }),
      "Patient discharged. Bed set to cleaning.",
    );
    refresh();
  }

  async function setStatus(b: Row, status: string) {
    await action.run(() => api("beds", `/v1/beds/${str(b.id)}`, { method: "PUT", body: { status } }), "Bed updated.");
    refresh();
  }

  const occRows = rows(occ.data).length ? rows(occ.data) : asArr((occ.data as Row | null)?.wards);

  return (
    <>
      <Card title="Occupancy">
        <Loading show={occ.loading} />
        <ErrorBox error={occ.error} />
        <Table
          rows={occRows}
          columns={[
            { key: "ward", label: "Ward", render: (r) => fmt(r.ward_name ?? r.name ?? r.ward ?? r.ward_code) },
            { key: "occupied", label: "Occupied" },
            { key: "capacity", label: "Capacity", render: (r) => fmt(r.capacity ?? r.total) },
            {
              key: "ratio",
              label: "Occupancy",
              render: (r) => {
                const ratio = Number(r.ratio ?? r.occupancy_ratio);
                return Number.isFinite(ratio) ? (
                  <span className={ratio > 0.85 ? "text-danger" : ""}>{Math.round(ratio * 100)}%</span>
                ) : (
                  "—"
                );
              },
            },
          ]}
        />
      </Card>
      <Card
        title="Beds"
        actions={
          <select value={ward} onChange={(e) => setWard(e.target.value)}>
            <option value="">All wards</option>
            {rows(wards.data).map((w) => (
              <option key={str(w.id)} value={str(w.id)}>
                {fmt(w.name)} ({fmt(w.type)})
              </option>
            ))}
          </select>
        }
      >
        <Loading show={beds.loading} />
        <ErrorBox error={beds.error} />
        <ErrorBox error={action.error} />
        <Success message={action.message} />
        <Table
          rows={rows(beds.data)}
          columns={[
            { key: "label", label: "Bed" },
            { key: "ward_id", label: "Ward", render: (r) => fmt(r.ward_name ?? r.ward_code ?? r.ward_id) },
            { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
            { key: "id", label: "Bed id", render: (r) => <code>{fmt(r.id)}</code> },
            {
              key: "actions",
              label: "",
              render: (b) =>
                !canWrite ? null : b.status === "occupied" && b.current_admission_id ? (
                  <div className="row">
                    {claims?.role === "nurse" && (
                      <button className="secondary" onClick={() => void transfer(b)}>
                        Transfer
                      </button>
                    )}
                    {claims?.role !== "admin" && (
                      <button className="danger" onClick={() => void discharge(b)}>
                        Discharge
                      </button>
                    )}
                  </div>
                ) : b.status !== "occupied" && claims?.role !== "doctor" ? (
                  <select value="" onChange={(e) => e.target.value && void setStatus(b, e.target.value)}>
                    <option value="">Set status…</option>
                    {["free", "cleaning", "maintenance"].map((s) => (
                      <option key={s}>{s}</option>
                    ))}
                  </select>
                ) : null,
            },
          ]}
        />
      </Card>
      {canWrite && claims?.role !== "admin" && (
        <Card title="Admit patient">
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault();
              void action
                .run(
                  () => api("beds", "/v1/admissions", { method: "POST", body: admit, idempotent: true }),
                  "Patient admitted.",
                )
                .then(refresh);
            }}
          >
            <Field label="Patient id">
              <input value={admit.patient_id} onChange={(e) => setAdmit({ ...admit, patient_id: e.target.value })} required />
            </Field>
            <Field label="Bed">
              <select value={admit.bed_id} onChange={(e) => setAdmit({ ...admit, bed_id: e.target.value })} required>
                <option value="">Select a free bed…</option>
                {rows(beds.data)
                  .filter((b) => b.status === "free")
                  .map((b) => (
                    <option key={str(b.id)} value={str(b.id)}>
                      {fmt(b.label)}
                    </option>
                  ))}
              </select>
            </Field>
            <Field label="Admitting doctor id">
              <input
                value={admit.admitting_doctor_id}
                onChange={(e) => setAdmit({ ...admit, admitting_doctor_id: e.target.value })}
                required
              />
            </Field>
            <button disabled={action.busy}>Admit</button>
          </form>
        </Card>
      )}
    </>
  );
}
