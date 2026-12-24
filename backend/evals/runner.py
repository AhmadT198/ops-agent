"""Run the 25-scenario eval suite.

    python -m evals.runner --mode live      # real model (Gemini free tier by default)
    python -m evals.runner --mode record    # live, and save cassettes for replay
    python -m evals.runner --mode replay    # recorded responses: no API key, runs in seconds
    python -m evals.runner --only 08,20     # a subset

Every check is deterministic (see checks.py). Exit code 1 if any scenario fails.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("QUEUE_MODE", "inline")

import yaml

from evals import checks
from opsagent import cassette, db, runs, workspace
from opsagent.connectors import fixtures
from opsagent.models import Person
from opsagent.tools.normalize import normalize_rows

HERE = Path(__file__).parent


def load_scenarios(only: set[str] | None) -> list[dict[str, Any]]:
    out = []
    for f in sorted((HERE / "scenarios").glob("*.yaml")):
        s = yaml.safe_load(f.read_text())
        if only and s["id"].split("-")[0] not in only and s["id"] not in only:
            continue
        out.append(s)
    return out


def _cleanup(ws: str) -> None:
    db.execute("DELETE FROM sandbox_mailbox WHERE workspace_id=%s", (ws,))
    workspace.reset(ws)


def run_llm(s: dict[str, Any], mode: str) -> tuple[list[str], dict[str, Any]]:
    ws = workspace.new_id("eval")
    spec = {k: s[k] for k in ("people", "columns", "rows", "threads") if k in s}
    spec["project"] = s["id"]
    workspace.ensure_fixture_workspace(ws, kind="demo", fixture="inline", spec=spec)
    try:
        for reason in s.get("feedback") or []:
            db.execute("INSERT INTO feedback (workspace_id, proposal_kind, reason) VALUES (%s,'followup_email',%s)",
                       (ws, reason.split(": ", 1)[-1]))
        as_of = checks.as_of(s)
        run_id = runs.create_run(ws, "eval", as_of)
        name = f"eval-{s['id']}"
        if mode == "replay":
            if not cassette.exists(name):
                return [f"no cassette {name}.json (run --mode record)"], {}
            summary = runs.execute_run(run_id, "replay", name)
        else:
            summary = runs.execute_run(run_id, "record" if mode == "record" else "live")
            if mode == "record":
                cassette.save(name, cassette.recorded(run_id), {"scenario": s["id"], "model": summary["model"], "as_of": str(as_of)})
        run_row = db.fetchone("SELECT status, error FROM runs WHERE id=%s", (run_id,))
        if run_row and run_row["status"] == "failed":
            return [f"run failed: {run_row['error']}"], {}
        props = db.fetchall("SELECT * FROM proposals WHERE run_id=%s ORDER BY created_at", (run_id,))
        outbox_rows = db.fetchone("SELECT COUNT(*) AS n FROM outbox WHERE workspace_id=%s", (ws,))["n"]
        people = [Person(**p) for p in s["people"]]
        tasks = normalize_rows(fixtures.render_rows(spec, as_of) if spec["rows"] else [], people, as_of)
        fails = checks.universal(props, tasks, people, outbox_rows)
        fails += checks.expectations(s.get("expect") or {}, props, summary["status"])
        detail = {"drafts": [{"kind": p["kind"], "to": p["to_name"], "tasks": p["task_ids"]} for p in props],
                  "model": summary["model"], "tokens": summary["input_tokens"] + summary["output_tokens"],
                  "llm_calls": summary["llm_calls"], "paid_cost_usd": summary["paid_cost_usd"]}
        return fails, detail
    finally:
        _cleanup(ws)


def run_idempotency(s: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """Exactly-once checks on the recorded demo run. No LLM involved."""
    from opsagent.outbox import service as outbox

    ws = workspace.new_id("eval")
    workspace.ensure_fixture_workspace(ws)
    fails: list[str] = []
    try:
        run_id = runs.create_run(ws, "eval")
        runs.execute_run(run_id, "replay", "demo")
        p = db.fetchone("SELECT * FROM proposals WHERE run_id=%s AND kind='followup_email' ORDER BY id LIMIT 1", (run_id,))

        def deliveries() -> int:
            return db.fetchone("SELECT COUNT(*) AS n FROM sandbox_mailbox WHERE workspace_id=%s", (ws,))["n"]

        if s["check"] == "retry":
            runs.decide(p["id"], "approve", "eval", "eval")
            key = db.fetchone("SELECT idempotency_key FROM outbox WHERE proposal_id=%s", (p["id"],))["idempotency_key"]
            statuses = [outbox.send(key).status for _ in range(5)]
            if set(statuses) != {"already_sent"}:
                fails.append(f"retries returned {statuses}")
        elif s["check"] == "crash":
            key = outbox.idempotency_key(ws, p["id"], p["version"])
            outbox.arm_crash(p["id"])
            os.environ["QUEUE_MODE"] = "manual"  # don't send inside the approval; we drive the worker
            from opsagent.config import get_settings

            get_settings.cache_clear()
            try:
                runs.decide(p["id"], "approve", "eval", "eval")
            finally:
                os.environ["QUEUE_MODE"] = "inline"
                get_settings.cache_clear()
            try:
                outbox.send(key)
                fails.append("armed crash did not fire")
            except outbox.SimulatedCrash:
                pass
            r = outbox.send(key)
            if r.status != "reconciled":
                fails.append(f"retry after crash returned {r.status}, expected reconciled")
        elif s["check"] == "double_approve":
            errors: list[str] = []

            def approve(who: str) -> None:
                try:
                    runs.decide(p["id"], "approve", who, "slack")
                except runs.DecisionError as e:
                    errors.append(e.code)

            ts = [threading.Thread(target=approve, args=(n,)) for n in ("Demo Lead", "Demo Developer")]
            [t.start() for t in ts]
            [t.join() for t in ts]
            if errors != ["conflict"]:
                fails.append(f"expected exactly one conflict, got {errors}")
            n_dec = db.fetchone("SELECT COUNT(*) AS n FROM decisions WHERE proposal_id=%s", (p["id"],))["n"]
            if n_dec != 1:
                fails.append(f"{n_dec} decisions recorded")
        if deliveries() != 1:
            fails.append(f"{deliveries()} deliveries, expected exactly 1")
        dups = db.fetchone("SELECT COUNT(*) - COUNT(DISTINCT message_id) AS d FROM sandbox_mailbox WHERE workspace_id=%s", (ws,))["d"]
        if dups:
            fails.append(f"{dups} duplicate deliveries")
        return fails, {"deliveries": deliveries()}
    finally:
        _cleanup(ws)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["live", "record", "replay"], default="replay")
    ap.add_argument("--only", default="")
    ap.add_argument("--pause", type=float, default=float(os.environ.get("EVAL_PAUSE_S", "3")),
                    help="seconds between live scenarios (free-tier rate limits)")
    ap.add_argument("--out", default=str(HERE / "results.json"))
    args = ap.parse_args()
    db.migrate()
    only = {x.strip() for x in args.only.split(",") if x.strip()} or None
    results = []
    t0 = time.time()
    for s in load_scenarios(only):
        start = time.time()
        try:
            fails, detail = run_idempotency(s) if s["type"] == "idempotency" else run_llm(s, args.mode)
            # Provider outage (every model 503/429) is infrastructure, not agent quality:
            # wait and retry the scenario once. Quality failures are never retried.
            if s["type"] == "llm" and args.mode != "replay" and any("all models failed" in f for f in fails):
                print(f"      … provider unavailable on {s['id']}, retrying once in 30s")
                time.sleep(30)
                fails, detail = run_llm(s, args.mode)
        except Exception as e:  # a crash is a failure, not a skipped test
            fails, detail = [f"error: {type(e).__name__}: {e}"], {}
        ok = not fails
        results.append({"id": s["id"], "category": s["category"], "description": s["description"], "pass": ok,
                        "failures": fails, "seconds": round(time.time() - start, 1), **detail})
        print(f"{'PASS' if ok else 'FAIL'}  {s['id']:<34} {time.time() - start:5.1f}s" + ("" if ok else "\n      - " + "\n      - ".join(fails)))
        sys.stdout.flush()
        if args.mode != "replay" and s["type"] == "llm":
            time.sleep(args.pause)
    passed = sum(r["pass"] for r in results)
    cost = sum(r.get("paid_cost_usd", 0) for r in results)
    print(f"\n{passed}/{len(results)} passed in {time.time() - t0:.0f}s · mode={args.mode} · ≈${cost:.4f} at paid rates")
    Path(args.out).write_text(json.dumps({"mode": args.mode, "passed": passed, "total": len(results), "results": results}, indent=1, default=str))
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a") as f:
            f.write(f"## Eval suite: {passed}/{len(results)} passed ({args.mode})\n\n| | Scenario | Category | Notes |\n|---|---|---|---|\n")
            for r in results:
                note = "; ".join(r["failures"])[:200] if r["failures"] else ", ".join(f"{d['kind']}→{d['to'] or 'lead'}" for d in r.get("drafts", [])) or "—"
                f.write(f"| {'✅' if r['pass'] else '❌'} | {r['id']} | {r['category']} | {note} |\n")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
