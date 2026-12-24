"""The demo's people have labels for names. Those share a first word, so the sheet has to write enough of the rest."""

from datetime import date

from opsagent import db, runs, workspace
from opsagent.connectors.fixtures import load_raw, people, render_rows
from opsagent.tools.normalize import cell, resolve_owner

OWNERS = {"T-101": "Demo Writer", "T-102": "Demo Photographer", "T-103": "Demo Customer", "T-104": "Demo Developer", "T-105": "Demo Developer",
          "T-106": None, "T-107": "Demo Writer", "T-108": "Demo Lead"}


def test_every_owner_in_the_demo_tracker_is_matched_to_the_right_person():
    spec = load_raw("demo")
    folk = people(spec)
    assert all(p.name.startswith("Demo ") for p in folk)
    assert all(p.email.endswith(".example") for p in folk)
    seen = {}
    for r in render_rows(spec, date(2026, 12, 23)):
        status, found = resolve_owner(cell(r, "owner"), folk)
        assert status == ("resolved" if OWNERS[r.cells["ID"]] else "missing"), r.cells["ID"]
        seen[r.cells["ID"]] = found[0].name if found else None
    assert seen == OWNERS


def test_a_sandbox_made_before_the_names_changed_still_works(demo_ws):
    """Contacts are saved when a sandbox is made, the tracker is read fresh. A returning visitor has old contacts."""
    db.execute("DELETE FROM people WHERE workspace_id=%s", (demo_ws,))
    db.execute("INSERT INTO people (workspace_id, name, email, role) VALUES (%s,'Old Writer','writer@old.example','team'),"
               "(%s,'Old Customer','customer@old.example','client')", (demo_ws, demo_ws))
    assert {p.name for p in workspace.load_context(demo_ws, date.today()).people} == {n for n in OWNERS.values() if n}
    run_id = runs.create_run(demo_ws, "replay")
    assert runs.execute_run(run_id, "replay", "demo")["drafted"] == 3
    got = {p["to_name"] for p in db.fetchall("SELECT to_name FROM proposals WHERE run_id=%s", (run_id,))}
    assert got == {"Demo Writer", "Demo Photographer", "Demo Customer"}
