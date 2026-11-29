"""Workspaces and context loading (demo fixtures, eval scenarios, or real connectors)."""

from __future__ import annotations

import secrets
from datetime import date
from typing import Any

from opsagent import db
from opsagent.config import get_settings
from opsagent.connectors import fixtures
from opsagent.models import Context, Person


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y')}"


def get(workspace_id: str) -> dict[str, Any] | None:
    return db.fetchone("SELECT * FROM workspaces WHERE id = %s", (workspace_id,))


def ensure_fixture_workspace(
    workspace_id: str, kind: str = "demo", fixture: str = "demo", spec: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Create a sandbox workspace seeded from a fixture (idempotent)."""
    ws = get(workspace_id)
    if ws:
        return ws
    spec = spec or fixtures.load_raw(fixture)
    settings = {"fixture": fixture, "approvers": spec.get("approvers", {})}
    if spec is not None and fixture == "inline":
        settings["spec"] = spec
    with db.tx() as c:
        c.execute(
            "INSERT INTO workspaces (id, kind, name, settings) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (workspace_id, kind, spec.get("project", "Demo"), db.jsonb(settings)),
        )
        for p in fixtures.people(spec):
            c.execute(
                "INSERT INTO people (workspace_id, name, email, role, slack_user_id) VALUES (%s,%s,%s,%s,%s) "
                "ON CONFLICT DO NOTHING",
                (workspace_id, p.name, p.email, p.role, p.slack_user_id),
            )
    return get(workspace_id)  # type: ignore[return-value]


def people(workspace_id: str) -> list[Person]:
    return [
        Person(**r)
        for r in db.fetchall(
            "SELECT name, email, role, slack_user_id FROM people WHERE workspace_id = %s ORDER BY name",
            (workspace_id,),
        )
        if r["name"].strip()  # a blank row left in the people list
    ]


def feedback(workspace_id: str) -> list[str]:
    rows = db.fetchall(
        "SELECT proposal_kind, reason FROM feedback WHERE workspace_id = %s ORDER BY id DESC LIMIT 10",
        (workspace_id,),
    )
    kind_label = {"stakeholder_update": "client update", "followup_email": "follow-up", "task_note": "task note"}
    return [f"On a rejected {kind_label.get(r['proposal_kind'], r['proposal_kind'])}: {r['reason']}" for r in reversed(rows)]


def fixture_spec(ws: dict[str, Any]) -> dict[str, Any]:
    st = ws.get("settings") or {}
    if st.get("spec"):
        return st["spec"]
    return fixtures.load_raw(st.get("fixture", "demo"))


def load_context(workspace_id: str, as_of: date) -> Context:
    ws = get(workspace_id)
    if ws is None:
        raise KeyError(workspace_id)
    if ws["kind"] in ("demo", "slack_demo"):
        spec = fixture_spec(ws)
        rows = fixtures.render_rows(spec, as_of)
        threads = fixtures.render_threads(spec, as_of)
        agency, sender = spec.get("agency_name", "Northwind Studio"), spec.get("sender_name", "Jordan Lee")
    else:
        from opsagent.connectors import gmail, sheets

        rows = sheets.read_rows(ws)
        # Only threads with people on the contacts list, never the rest of the inbox. The ops
        # lead is the mailbox owner, so "from: lead" would match all of their own mail.
        leads = get_settings().ops_leads
        contacts = [p.email for p in people(workspace_id)
                    if p.email and p.role != "ops_lead" and p.email.lower() not in leads]
        threads = gmail.recent_threads(ws, contacts)
        agency = ws["settings"].get("agency_name", ws["name"])
        sender = ws["settings"].get("sender_name", "")
    return Context(
        workspace_id=workspace_id,
        as_of=as_of,
        rows=rows,
        threads=threads,
        people=people(workspace_id),
        feedback=feedback(workspace_id),
        agency_name=agency,
        sender_name=sender,
    )


def sheet_preview(workspace_id: str, as_of: date) -> dict[str, Any]:
    """The read-only sheet shown on the demo landing page."""
    ws = get(workspace_id)
    if ws is None:
        raise KeyError(workspace_id)
    spec = fixture_spec(ws)
    rows = fixtures.render_rows(spec, as_of)
    return {
        "project": spec.get("project", ""),
        "columns": ["ID", *spec["columns"]],
        "rows": [r.cells for r in rows],
        "threads": [t.model_dump(mode="json") for t in fixtures.render_threads(spec, as_of)],
    }


def reset(workspace_id: str) -> None:
    """Delete a workspace and everything it produced, including its simulated mail and run checkpoints."""
    for t in _CHECKPOINT_TABLES:
        db.execute(f"DELETE FROM {t} WHERE thread_id IN (SELECT id FROM runs WHERE workspace_id = %s)", (workspace_id,))
    db.execute("DELETE FROM sandbox_mailbox WHERE workspace_id = %s", (workspace_id,))
    db.execute("DELETE FROM workspaces WHERE id = %s", (workspace_id,))


_CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")  # LangGraph's own tables


def delete_orphan_checkpoints() -> int:
    """Checkpoints hold the tracker rows and emails a run read; they go when the run goes."""
    return sum(
        db.execute(f"DELETE FROM {t} c WHERE NOT EXISTS (SELECT 1 FROM runs r WHERE r.id = c.thread_id)")
        for t in _CHECKPOINT_TABLES
    )
