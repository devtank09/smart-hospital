import { useCallback, useState } from "react";
import { api, rows, type Row } from "../api/client";
import { asArr, asObj, fmt, str } from "../api/format";
import { useAction, useLoad } from "../api/useLoad";
import { AiNotice, Badge, Card, Citations, ErrorBox, Field, Loading, Success, Table } from "./ui";

/** Approval queue (L2 human-in-the-loop): /api/agents/v1/approvals (docs/05 §3.1). */
export function ApprovalQueue() {
  const [status, setStatus] = useState("pending");
  const loader = useCallback(() => api("agents", "/v1/approvals", { query: { status } }), [status]);
  const list = useLoad(loader);
  const [selected, setSelected] = useState<string | null>(null);

  return (
    <>
      <Card
        title="Approval queue"
        actions={
          <div className="row">
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              {["pending", "approved", "rejected", "expired"].map((s) => (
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
          empty="No approval tasks."
          columns={[
            { key: "action_type", label: "Action" },
            { key: "agent", label: "Agent" },
            { key: "resource_ref", label: "Resource" },
            { key: "status", label: "Status", render: (r) => <Badge value={r.status} /> },
            { key: "created_at", label: "Created" },
            { key: "expires_at", label: "Expires" },
            {
              key: "open",
              label: "",
              render: (r) => <button onClick={() => setSelected(str(r.id))}>Open</button>,
            },
          ]}
        />
      </Card>
      {selected && (
        <ApprovalDetail
          key={selected}
          id={selected}
          onDone={() => {
            setSelected(null);
            void list.reload();
          }}
        />
      )}
    </>
  );
}

function draftText(draft: Row): string {
  if (Array.isArray(draft.statements)) {
    return asArr(draft.statements)
      .map((s) => str(s.text))
      .join("\n");
  }
  if (typeof draft.text === "string") return draft.text;
  if (typeof draft.explanation === "string") return draft.explanation;
  return JSON.stringify(draft, null, 2);
}

function ApprovalDetail({ id, onDone }: { id: string; onDone: () => void }) {
  const loader = useCallback(() => api<Row>("agents", `/v1/approvals/${id}`), [id]);
  const task = useLoad(loader);
  const action = useAction();
  const [edited, setEdited] = useState<string | null>(null);
  const [reason, setReason] = useState("");

  const t = task.data ?? {};
  const draft = asObj(t.draft);
  const statements = asArr(draft.statements);
  const sources = draft.citations ?? draft.sources ?? t.sources;
  const content = edited ?? draftText(draft);

  async function decide(decision: "approve" | "reject") {
    if (decision === "reject" && !reason.trim()) {
      action.setError(new Error("A reason is required to reject."));
      return;
    }
    let editedContent: unknown = undefined;
    if (edited !== null) {
      if (Array.isArray(draft.statements)) {
        const lines = edited.split("\n").filter((l) => l.trim());
        editedContent = {
          ...draft,
          statements: lines.map((text, i) => ({ text, source_ref: statements[i]?.source_ref ?? null })),
        };
      } else if (typeof draft.text === "string") {
        editedContent = { ...draft, text: edited };
      } else {
        try {
          editedContent = JSON.parse(edited);
        } catch {
          editedContent = edited;
        }
      }
    }
    const r = await action.run(() =>
      api("agents", `/v1/approvals/${id}/decision`, {
        method: "POST",
        body: {
          decision,
          ...(editedContent !== undefined ? { edited_content: editedContent } : {}),
          ...(reason.trim() ? { reason: reason.trim() } : {}),
        },
      }),
    );
    if (r !== undefined) onDone();
  }

  return (
    <Card title={`Approval ${id}`}>
      <Loading show={task.loading} />
      <ErrorBox error={task.error} />
      {task.data && (
        <>
          <p>
            <strong>{fmt(t.action_type)}</strong> by <em>{fmt(t.agent)}</em> · required role {fmt(t.required_role)} ·{" "}
            <Badge value={t.status} />
          </p>
          <AiNotice />
          {statements.length > 0 && (
            <div className="small">
              <strong>Draft statements and their sources:</strong>
              <ol>
                {statements.map((s, i) => (
                  <li key={i}>
                    {fmt(s.text)} <span className="muted">[source: {fmt(s.source_ref)}]</span>
                  </li>
                ))}
              </ol>
            </div>
          )}
          {asArr(draft.source_refs).length > 0 && <p className="small">Sources: {fmt(draft.source_refs)}</p>}
          <Citations items={sources} />
          <Field label="Content (edit before approving)">
            <textarea rows={10} value={content} onChange={(e) => setEdited(e.target.value)} />
          </Field>
          <Field label="Reason (required to reject)">
            <input value={reason} onChange={(e) => setReason(e.target.value)} />
          </Field>
          <div className="row">
            <button disabled={action.busy || t.status !== "pending"} onClick={() => void decide("approve")}>
              Approve
            </button>
            <button
              className="danger"
              disabled={action.busy || t.status !== "pending"}
              onClick={() => void decide("reject")}
            >
              Reject
            </button>
          </div>
          <ErrorBox error={action.error} />
        </>
      )}
      <Success message={action.message} />
    </Card>
  );
}
