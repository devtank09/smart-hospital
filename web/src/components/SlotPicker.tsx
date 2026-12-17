import { useCallback, useState } from "react";
import { api, rows, type Row } from "../api/client";
import { fmt, str, todayIso } from "../api/format";
import { useLoad } from "../api/useLoad";
import { ErrorBox, Field, Loading, Table } from "./ui";

/** Department + date → free slots (GET /api/appointments/v1/appointments/slots). */
export function SlotPicker({ onPick, pickLabel = "Book", busy }: { onPick: (slot: Row) => void; pickLabel?: string; busy?: boolean }) {
  const depLoader = useCallback(() => api("doctors", "/v1/departments"), []);
  const deps = useLoad(depLoader);
  const [department, setDepartment] = useState("");
  const [date, setDate] = useState(todayIso());
  const [query, setQuery] = useState<{ department: string; date: string } | null>(null);

  const slotLoader = useCallback(
    () => (query ? api("appointments", "/v1/appointments/slots", { query }) : Promise.resolve(null)),
    [query],
  );
  const slots = useLoad(slotLoader);

  return (
    <div>
      <ErrorBox error={deps.error} />
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          if (department) setQuery({ department, date });
        }}
      >
        <Field label="Department">
          <select value={department} onChange={(e) => setDepartment(e.target.value)} required>
            <option value="">Select…</option>
            {rows(deps.data).map((d) => (
              <option key={str(d.code ?? d.id)} value={str(d.code)}>
                {fmt(d.name)} ({fmt(d.code)})
              </option>
            ))}
          </select>
        </Field>
        <Field label="Date">
          <input type="date" value={date} min={todayIso()} onChange={(e) => setDate(e.target.value)} required />
        </Field>
        <button disabled={!department}>Find free slots</button>
      </form>
      <Loading show={slots.loading} />
      <ErrorBox error={slots.error} />
      {query && !slots.loading && (
        <Table
          rows={rows(slots.data)}
          empty="No free slots for this department and date."
          columns={[
            { key: "slot_start", label: "Start" },
            { key: "doctor_name", label: "Doctor", render: (r) => fmt(r.doctor_name ?? r.doctor_id) },
            { key: "department", label: "Department", render: (r) => fmt(r.department ?? r.department_code ?? query.department) },
            {
              key: "pick",
              label: "",
              render: (r) => (
                <button disabled={busy} onClick={() => onPick({ ...r, department_code: query.department })}>
                  {pickLabel}
                </button>
              ),
            },
          ]}
        />
      )}
    </div>
  );
}
