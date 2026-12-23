"""The demo's people have plainly fake names. Owners are matched by first word, so those have to stay distinct."""

from datetime import date

from opsagent import db, runs, workspace
from opsagent.connectors.fixtures import load_raw, people, render_rows
from opsagent.tools.normalize import cell, resolve_owner

OWNERS = {"T-101": "Tess Tester", "T-102": "Max Mockup", "T-103": "Dana Demo", "T-104": "Sam Sample", "T-105": "Sam Sample",
          "T-106": None, "T-107": "Tess Tester", "T-108": "Pat Placeholder"}


def test_every_owner_in_the_demo_tracker_is_matched_to_the_right_person():
    spec = load_raw("demo")
    folk = people(spec)
    assert len({p.name.split()[0].lower() for p in folk}) == len(folk)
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
    db.execute("INSERT INTO people (workspace_id, name, email, role) VALUES (%s,'Priya Raman','priya@old.example','team'),"
               "(%s,'Dana Whitfield','dana@old.example','client')", (demo_ws, demo_ws))
    assert {p.name for p in workspace.load_context(demo_ws, date.today()).people} == {n for n in OWNERS.values() if n}
    run_id = runs.create_run(demo_ws, "replay")
    assert runs.execute_run(run_id, "replay", "demo")["drafted"] == 3
    got = {p["to_name"] for p in db.fetchall("SELECT to_name FROM proposals WHERE run_id=%s", (run_id,))}
    assert got == {"Tess Tester", "Max Mockup", "Dana Demo"}
