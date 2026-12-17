/**
 * Gateway routing (ADR-008 / docs/08 §3): /api/<service-short>/v1/...
 * Change the base URL with VITE_API_BASE, or a service prefix here.
 */
export const API_BASE: string = (import.meta.env.VITE_API_BASE || "/api").replace(/\/+$/, "");

export const SERVICE_PREFIX = {
  identity: "identity",
  patients: "patients",
  doctors: "doctors",
  appointments: "appointments",
  emr: "emr",
  lab: "lab",
  pharmacy: "pharmacy",
  billing: "billing",
  beds: "beds",
  notifications: "notifications",
  agents: "agents",
} as const;

export type Service = keyof typeof SERVICE_PREFIX;

/** Builds a gateway URL. `path` is the service path from docs/03, e.g. "/v1/appointments". */
export function serviceUrl(service: Service, path: string): string {
  const p = path.startsWith("/") ? path : `/${path}`;
  return `${API_BASE}/${SERVICE_PREFIX[service]}${p}`;
}
