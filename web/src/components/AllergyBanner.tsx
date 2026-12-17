import type { Row } from "../api/client";
import { fmt } from "../api/format";

/** Allergies are always shown prominently at the top of an encounter (docs/03 §5). */
export function AllergyBanner({ allergies }: { allergies: Row[] }) {
  return (
    <div className={`allergy-banner ${allergies.length ? "" : "none"}`} role="alert">
      <strong>Allergies:</strong>{" "}
      {allergies.length === 0
        ? "No known allergies recorded."
        : allergies
            .map((a) => `${fmt(a.substance)}${a.substance_class ? ` [${fmt(a.substance_class)}]` : ""} — ${fmt(a.reaction)} (${fmt(a.severity)})`)
            .join(" · ")}
    </div>
  );
}
