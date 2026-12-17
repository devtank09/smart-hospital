export type Role =
  | "patient"
  | "receptionist"
  | "doctor"
  | "nurse"
  | "lab_technician"
  | "pharmacist"
  | "billing_officer"
  | "admin";

export interface Claims {
  sub: string;
  role: Role;
  patient_id?: string | null;
  staff_id?: string | null;
  exp: number;
  username?: string;
}

/** Decodes the JWT payload (no signature verification: the gateway and services verify). */
export function decodeJwt(token: string): Claims | null {
  try {
    const part = token.split(".")[1];
    if (!part) return null;
    const b64 = part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "=");
    const json = decodeURIComponent(
      Array.from(atob(b64))
        .map((c) => `%${c.charCodeAt(0).toString(16).padStart(2, "0")}`)
        .join(""),
    );
    const claims = JSON.parse(json) as Claims;
    if (!claims.role || typeof claims.exp !== "number") return null;
    return claims;
  } catch {
    return null;
  }
}

export function isExpired(c: Claims): boolean {
  return c.exp * 1000 <= Date.now();
}
