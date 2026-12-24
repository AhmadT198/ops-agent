"""Re-record the run the public demo falls back to (fixtures/cassettes/demo.json).

    python -m evals.record_demo            # live model, local database; prints what it recorded
    python -m evals.record_demo --save     # and replaces the cassette, if it passes every check

Dates are stored as day offsets (see opsagent.cassette), so the recording is right on any day.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, timedelta

os.environ.setdefault("QUEUE_MODE", "inline")

from evals import checks
from opsagent import cassette, db, runs, workspace
from opsagent.config import get_settings
from opsagent.connectors import fixtures
from opsagent.tools.normalize import normalize_rows

FORMATS = ["%A %-d %B", "%A, %-d %B", "%a %-d %b", "%a, %-d %b", "%A %d %B", "%A, %d %B", "%a %d %b", "%a, %d %b", "%a %b %d", "%a %b %-d", "%A, %B %-d", "%A %B %-d", "%-d %B", "%B %-d",
           "%B %d", "%-d %b", "%d %b", "%b %-d", "%b %d", "%Y-%m-%d"]


def with_offsets(text: str, as_of: date) -> str:
    """Replace every literal date near `as_of` by its offset. Longest formats first."""
    for fmt in FORMATS:
        for n in range(-30, 31):
            literal = (as_of + timedelta(days=n)).strftime(fmt)
            text = re.sub(rf"(?<![\w|{{-]){re.escape(literal)}(?![\w|-])", f"{{{{{n}|{fmt}}}}}", text)
    return text


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true")
    args = ap.parse_args()
    as_of = checks.DEFAULT_AS_OF
    ws = workspace.new_id("eval")
    workspace.ensure_fixture_workspace(ws)
    try:
        run_id = runs.create_run(ws, "eval", as_of)
        for e in runs.stream_run(run_id, "record", "", chain=get_settings().demo_llm_chain):
            if e.get("label"):
                print("  ", e["label"])
        msgs = cassette.recorded(run_id)
        for m in msgs:  # provider signatures: large, and meaningless outside the original session
            m.additional_kwargs = {}
        s = runs.summary(run_id)
        props = db.fetchall("SELECT * FROM proposals WHERE run_id=%s ORDER BY created_at", (run_id,))
        spec = fixtures.load_raw("demo")
        people = fixtures.people(spec)
        fails = checks.universal(props, normalize_rows(fixtures.render_rows(spec, as_of), people, as_of), people, 0)
        kinds = sorted(p["kind"] for p in props)
        if kinds != ["followup_email", "followup_email", "stakeholder_update"]:
            fails.append(f"expected 2 follow-ups and 1 client update, got {kinds}")
        late = [(as_of + timedelta(days=n)).strftime("%a %-d %b") for n in (-5, -3, -2)]
        fails += [f"the client update leaves out {d}" for p in props if p["kind"] == "stakeholder_update" for d in late if d not in p["body_current"]]
        for p in props:
            print(f"\n== {p['kind']} to {p['to_name']}: {p['subject']}\n{p['body_current']}\n[{p['reason']}]")
        print(f"\nmodel {s['model']}, {s['input_tokens'] + s['output_tokens']} tokens, ${s['paid_cost_usd']:.4f} at paid rates")
        print("FAILED: " + "; ".join(fails) if fails else "passes every check")
        if args.save and not fails:
            read = db.fetchone("SELECT output FROM trace_events WHERE run_id=%s AND name='read_tracker'", (run_id,))
            dates = {d["written"]: d["due"] for d in read["output"]["dates"] if d["by"] == "ai"} if read else {}
            path = cassette.save("demo", msgs, {"fixture": "demo", "model": s["model"], "recorded": str(as_of), "dates": dates})
            path.write_text(with_offsets(json.dumps(json.loads(path.read_text()), indent=1), as_of).replace(
                with_offsets(f'"recorded": "{as_of}"', as_of), f'"recorded": "{as_of}"'))
            print("saved", path.name)
        return 1 if fails else 0
    finally:
        workspace.reset(ws)


if __name__ == "__main__":
    sys.exit(main())
