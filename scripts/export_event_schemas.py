"""Export event contracts (sh_common.events) to events/schemas/*.json and examples (deliverable: event catalogue
with schemas). Run: python -m uv run --all-packages python scripts/export_event_schemas.py [--check]"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from sh_common.events import EVENT_MODELS, TOPIC_OF, EventEnvelope

ROOT = Path(__file__).resolve().parents[1] / "events"


def render() -> dict[Path, str]:
    out: dict[Path, str] = {}
    env = EventEnvelope.model_json_schema()
    out[ROOT / "schemas" / "_envelope.v1.json"] = json.dumps(env, indent=2) + "\n"
    rows = ["| Event | Topic | Schema |", "|---|---|---|"]
    for name, model in sorted(EVENT_MODELS.items()):
        schema = model.model_json_schema()
        schema["$id"] = f"https://smarthospital.local/events/{name}.v1.json"
        schema["x-topic"] = TOPIC_OF[name]
        out[ROOT / "schemas" / f"{name}.v1.json"] = json.dumps(schema, indent=2) + "\n"
        rows.append(f"| {name} | `{TOPIC_OF[name]}` | [schemas/{name}.v1.json](schemas/{name}.v1.json) |")
    out[ROOT / "README.md"] = (
        "# Event catalogue\n\nGenerated from `common/sh_common/events.py` (single source of truth) by "
        "`scripts/export_event_schemas.py`. Envelope: [schemas/_envelope.v1.json](schemas/_envelope.v1.json). "
        "Rules and subscriptions: [docs/04-events-spec.md](../docs/04-events-spec.md).\n\n" + "\n".join(rows) + "\n")
    return out


def main() -> int:
    files = render()
    if "--check" in sys.argv:
        stale = [str(p) for p, c in files.items() if not p.exists() or p.read_text() != c]
        if stale:
            print("event schemas out of date:", *stale, sep="\n  ")
            return 1
        print("event schemas up to date")
        return 0
    for p, c in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(c)
    print(f"wrote {len(files)} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
