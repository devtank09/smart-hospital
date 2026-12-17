import { useState, type FormEvent } from "react";
import { api } from "../api/client";
import { AiNotice, Badge, Card, Citations, ErrorBox, Field } from "./ui";

type ChatStatus = "ok" | "needs_confirmation" | "pending_approval" | "escalated" | "blocked";

interface ChatResponse {
  conversation_id: string;
  reply: string;
  agent?: string;
  status: ChatStatus;
  citations?: unknown[];
  ai_generated?: boolean;
  approval_id?: string;
}

interface Message {
  from: "user" | "ai";
  text: string;
  res?: ChatResponse;
}

const STATUS_HELP: Record<ChatStatus, string> = {
  ok: "",
  needs_confirmation: "The assistant needs your explicit confirmation before acting. Reply \"yes, confirm\" to proceed.",
  pending_approval: "This action is waiting for approval by a member of staff.",
  escalated: "Escalated to the nurse station. If this is an emergency, call emergency services or go to the Emergency Department now.",
  blocked: "This request was blocked by a safety guardrail.",
};

export interface ChatContext {
  patient_id?: string;
  encounter_id?: string;
  invoice_id?: string;
}

/** Orchestrator chat client: POST /api/agents/v1/chat (docs/05 §3.1). */
export function Chat({
  title,
  placeholder,
  contextFields = [],
  fixedContext = {},
}: {
  title: string;
  placeholder?: string;
  contextFields?: (keyof ChatContext)[];
  fixedContext?: ChatContext;
}) {
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [ctx, setCtx] = useState<ChatContext>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function send(e: FormEvent) {
    e.preventDefault();
    const message = input.trim();
    if (!message) return;
    setInput("");
    setError(null);
    setMessages((m) => [...m, { from: "user", text: message }]);
    setBusy(true);
    try {
      const context: ChatContext = { ...fixedContext };
      for (const k of contextFields) if (ctx[k]) context[k] = ctx[k];
      const res = await api<ChatResponse>("agents", "/v1/chat", {
        method: "POST",
        body: {
          ...(conversationId ? { conversation_id: conversationId } : {}),
          message,
          ...(Object.keys(context).length ? { context } : {}),
        },
      });
      setConversationId(res.conversation_id);
      setMessages((m) => [...m, { from: "ai", text: res.reply, res }]);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  function reset() {
    setConversationId(null);
    setMessages([]);
    setError(null);
  }

  return (
    <Card
      title={title}
      actions={
        <button className="secondary" onClick={reset} type="button">
          New conversation
        </button>
      }
    >
      {contextFields.length > 0 && (
        <div className="row">
          {contextFields.map((k) => (
            <Field key={k} label={k.replace(/_/g, " ")}>
              <input value={ctx[k] ?? ""} onChange={(e) => setCtx({ ...ctx, [k]: e.target.value })} />
            </Field>
          ))}
        </div>
      )}
      <div className="chat">
        {messages.length === 0 && <p className="muted">Start the conversation below.</p>}
        {messages.map((m, i) => (
          <div key={i} className={`msg ${m.from}`}>
            {m.from === "ai" && m.res && (
              <div className="msg-meta">
                <AiNotice />
                <span className="small muted">{m.res.agent ?? "assistant"}</span>{" "}
                {m.res.status !== "ok" && <Badge value={m.res.status} />}
              </div>
            )}
            <div className="msg-text">{m.text}</div>
            {m.res && STATUS_HELP[m.res.status] && (
              <div className={`alert ${m.res.status === "escalated" ? "error" : "warn"} small`}>
                {STATUS_HELP[m.res.status]}
                {m.res.approval_id && (
                  <>
                    {" "}
                    Approval id: <code>{m.res.approval_id}</code>
                  </>
                )}
              </div>
            )}
            {m.res && <Citations items={m.res.citations} />}
          </div>
        ))}
        {busy && <p className="muted">Assistant is thinking…</p>}
      </div>
      <ErrorBox error={error} />
      <form className="row" onSubmit={send}>
        <input
          className="grow"
          value={input}
          placeholder={placeholder ?? "Type a message"}
          onChange={(e) => setInput(e.target.value)}
          disabled={busy}
        />
        <button disabled={busy || !input.trim()}>Send</button>
      </form>
      {conversationId && <p className="small muted">Conversation: {conversationId}</p>}
    </Card>
  );
}
