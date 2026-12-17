import type { ReactNode } from "react";
import { ApiError, type Row } from "../api/client";
import { AI_DISCLAIMER, fmt } from "../api/format";

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  if (error instanceof ApiError) {
    return (
      <div className="alert error" role="alert">
        <strong>{error.message}</strong>
        <div className="muted small">
          {error.code} · HTTP {error.status} · correlation id: <code>{error.correlationId}</code>
        </div>
        {error.details.length > 0 && (
          <ul className="small">
            {error.details.map((d, i) => (
              <li key={i}>{d.field ? `${d.field}: ${d.issue ?? ""}` : JSON.stringify(d)}</li>
            ))}
          </ul>
        )}
      </div>
    );
  }
  return (
    <div className="alert error" role="alert">
      {error instanceof Error ? error.message : String(error)}
    </div>
  );
}

export function Success({ message }: { message: string | null }) {
  return message ? <div className="alert ok">{message}</div> : null;
}

export function AiNotice() {
  return (
    <div className="ai-notice">
      <span className="badge ai">AI-generated</span> <span className="small">{AI_DISCLAIMER}</span>
    </div>
  );
}

export function Badge({ value }: { value: unknown }) {
  const v = fmt(value);
  return <span className={`badge s-${v.replace(/[^a-z_]/gi, "")}`}>{v}</span>;
}

export interface Column {
  key: string;
  label: string;
  render?: (row: Row) => ReactNode;
}

export function Table({ rows, columns, empty = "No records." }: { rows: Row[]; columns: Column[]; empty?: string }) {
  if (rows.length === 0) return <p className="muted">{empty}</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c.key}>{c.label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={String(r.id ?? r.prescription_id ?? i)}>
              {columns.map((c) => (
                <td key={c.key}>{c.render ? c.render(r) : fmt(r[c.key])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
    </label>
  );
}

export function Card({ title, children, actions }: { title?: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="card">
      {(title || actions) && (
        <div className="card-head">
          {title && <h2>{title}</h2>}
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}

export function Loading({ show }: { show: boolean }) {
  return show ? <p className="muted">Loading…</p> : null;
}

export function Citations({ items }: { items: unknown }) {
  if (!Array.isArray(items) || items.length === 0) return null;
  return (
    <div className="citations small">
      <strong>Sources:</strong>
      <ul>
        {(items as Row[]).map((c, i) => (
          <li key={i}>
            {c.source_uri ? (
              <a href={String(c.source_uri)} target="_blank" rel="noreferrer">
                {fmt(c.title ?? c.source_uri)}
              </a>
            ) : (
              fmt(c.title ?? c.doc_id ?? c)
            )}
            {c.section ? ` — ${fmt(c.section)}` : ""}
            {c.chunk ? ` (chunk ${fmt(c.chunk)})` : ""}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function KeyValues({ data, keys }: { data: Row; keys?: string[] }) {
  const ks = keys ?? Object.keys(data).filter((k) => typeof data[k] !== "object" || data[k] === null);
  return (
    <dl className="kv">
      {ks.map((k) => (
        <div key={k}>
          <dt>{k.replace(/_/g, " ")}</dt>
          <dd>{fmt(data[k])}</dd>
        </div>
      ))}
    </dl>
  );
}
