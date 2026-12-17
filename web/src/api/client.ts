import { serviceUrl, type Service } from "./routes";

export const TOKEN_KEY = "sh_token";
export const UNAUTHORIZED_EVENT = "sh:unauthorized";

export interface ErrorDetail {
  field?: string;
  issue?: string;
  [k: string]: unknown;
}

/** Error parsed from the standard envelope {error:{code,message,correlation_id,details}}. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly correlationId: string;
  readonly details: ErrorDetail[];
  readonly body: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    correlationId: string,
    details: ErrorDetail[],
    body: Record<string, unknown>,
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.correlationId = correlationId;
    this.details = details;
    this.body = body;
  }
}

export type Query = Record<string, string | number | boolean | null | undefined>;

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "DELETE";
  body?: unknown;
  query?: Query;
  headers?: Record<string, string>;
  /** Adds an Idempotency-Key header (docs/08 §3). */
  idempotent?: boolean;
}

export function getToken(): string | null {
  return sessionStorage.getItem(TOKEN_KEY);
}

export function newId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function buildQuery(query?: Query): string {
  if (!query) return "";
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== null && v !== "") params.set(k, String(v));
  }
  const s = params.toString();
  return s ? `?${s}` : "";
}

export async function api<T = unknown>(service: Service, path: string, opts: RequestOptions = {}): Promise<T> {
  const correlationId = newId();
  const headers: Record<string, string> = {
    Accept: "application/json",
    "x-correlation-id": correlationId,
    ...opts.headers,
  };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.idempotent) headers["Idempotency-Key"] = newId();

  let res: Response;
  try {
    res = await fetch(serviceUrl(service, path) + buildQuery(opts.query), {
      method: opts.method ?? "GET",
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
  } catch {
    throw new ApiError(0, "NETWORK_ERROR", "Cannot reach the API gateway.", correlationId, [], {});
  }

  const text = await res.text();
  let json: unknown = null;
  if (text) {
    try {
      json = JSON.parse(text);
    } catch {
      json = null;
    }
  }

  if (!res.ok) {
    const env = (json as { error?: Record<string, unknown> } | null)?.error ?? {};
    const err = new ApiError(
      res.status,
      String(env.code ?? `HTTP_${res.status}`),
      String(env.message ?? (res.statusText || "Request failed")),
      String(env.correlation_id ?? res.headers.get("x-correlation-id") ?? correlationId),
      Array.isArray(env.details) ? (env.details as ErrorDetail[]) : [],
      env,
    );
    if (res.status === 401 && token) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    throw err;
  }
  return json as T;
}

export interface Page<T> {
  items: T[];
  page: number;
  page_size: number;
  total: number;
}

/** Accepts a paginated envelope or a bare array and returns the rows. */
export function rows<T = Row>(data: unknown): T[] {
  if (Array.isArray(data)) return data as T[];
  if (data && typeof data === "object" && Array.isArray((data as Page<T>).items)) return (data as Page<T>).items;
  return [];
}

export type Row = Record<string, unknown>;
