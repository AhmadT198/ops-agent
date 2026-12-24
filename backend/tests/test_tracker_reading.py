"""Reading a messy tracker must never hide an overdue task. Doubt means "show it to a person"."""

from datetime import date

import pytest

from opsagent import db, runs, workspace
from opsagent.connectors import sheets
from opsagent.models import Context, Person, TrackerRow
from opsagent.tools.agent_tools import ToolError, needs_attention, validate_draft
from opsagent.tools.normalize import check_columns, normalize_rows, normalize_status, overdue, parse_due

TODAY = date(2026, 11, 28)
PEOPLE = [Person(name="Demo Writer", email="p@x.example"), Person(name="Demo Developer", email="s@x.example"),
          Person(name="Demo Customer", email="d@x.example", role="client"),
          Person(name="Demo Buyer", email="l@x.example", role="client")]


def rows(*cells):
    return [TrackerRow(row=i, cells=c) for i, c in enumerate(cells, start=2)]


def late(*cells):
    return [t.id for t in overdue(normalize_rows(rows(*cells), PEOPLE, TODAY))]


@pytest.mark.parametrize("raw", [
    "Not done", "not complete", "Incomplete", "unfinished", "Almost done", "Nearly finished", "50% complete", "90% done",
    "50%", "Awaiting delivery", "not live yet", "Not shipped", "Isn’t done", "To be delivered", "Going live Monday",
    "Go live pending", "Done?", "Part done", "Partially complete", "Done when Demo Developer signs off", "Will be done Friday",
    "Delivered, awaiting sign-off", "done - in review", "undone", "Half done", "Needs to be closed",
])
def test_unfinished_work_never_counts_as_done(raw):
    assert normalize_status(raw) != "done"
    assert late({"ID": "T-1", "Task": "X", "Owner": "Demo Writer", "Due": "2026-11-20", "Status": raw}) == ["T-1"]


@pytest.mark.parametrize("raw", ["Done", "Done ✅", "✅", "DONE!", "complete", "Completed", "shipped", "Closed", "finished",
                                 "Delivered", "Live", "100%", "100% complete", "Done (no issues)", "Cancelled", "won't do"])
def test_finished_work_counts_as_done(raw):
    assert normalize_status(raw) == "done"


def test_two_rows_with_the_same_id_are_both_tasks():
    tasks = normalize_rows(rows(
        {"ID": "T-1", "Task": "First", "Owner": "Demo Writer", "Due": "2026-11-20", "Status": "todo"},
        {"ID": "T-1", "Task": "Copied row", "Owner": "Demo Developer", "Due": "2026-11-21", "Status": "todo"}), PEOPLE, TODAY)
    assert [(t.id, t.title) for t in overdue(tasks)] == [("T-1", "First"), ("T-1-row3", "Copied row")]


def test_a_row_without_a_title_is_still_work_but_a_separator_is_not():
    got = normalize_rows(rows(
        {"ID": "", "Task": "", "Owner": "", "Due": "", "Status": "PHASE 2"},
        {"ID": "T-2", "Task": "", "Owner": "Demo Writer", "Due": "2026-11-20", "Status": ""}), PEOPLE, TODAY)
    assert [(t.id, t.title) for t in got] == [("T-2", "(untitled, row 3)")]
    assert overdue(got)


@pytest.mark.parametrize("header", ["Due date", "Deadline", "due  DATE ", "Due by"])
def test_the_due_column_wins_over_a_date_column_that_comes_first(header):
    r = {"Date": "2027-01-01", "Task": "X", header: "2026-11-20", "Owner": "Demo Writer"}
    assert late(r) == ["row-2"]


def test_an_empty_preferred_column_falls_back_to_the_next():
    assert late({"Due": "", "Deadline": "2026-11-20", "Task": "X", "Owner": "Demo Writer"}) == ["row-2"]


@pytest.mark.parametrize("cells", [{"Website copy": "Logo", "Demo Writer": "Demo Developer", "20 Nov": "25 Nov"}, {"Task": "X", "Owner": "P"},
                                   {"Due": "2026-11-20", "Owner": "P"}])
def test_a_sheet_without_the_needed_headers_is_an_error_not_an_empty_tracker(cells):
    from opsagent.tools.normalize import TrackerError

    with pytest.raises(TrackerError, match="column"):
        check_columns(rows(cells))


def test_missing_headers_fail_the_run_with_a_useful_message(demo_ws, monkeypatch):
    monkeypatch.setattr(sheets, "read_rows", lambda ws: rows({"Website copy": "Logo", "20 Nov": "25 Nov"}))
    from opsagent.connectors import gmail

    monkeypatch.setattr(gmail, "recent_threads", lambda ws, emails: [])
    db.execute("UPDATE workspaces SET kind='real' WHERE id=%s", (demo_ws,))
    s = runs.execute_run(runs.create_run(demo_ws, "web"))
    err = db.fetchone("SELECT error FROM runs WHERE id=%s", (s["run_id"],))["error"]
    assert s["status"] == "failed" and "Task column and a Due column" in err and "website copy" in err


def test_an_empty_or_header_only_sheet_is_fine():
    check_columns(sheets.rows_from_values([]))
    check_columns(sheets.rows_from_values([["Task", "Due"]]))


def test_the_sheet_is_read_to_the_end(monkeypatch):
    import httpx

    from opsagent.connectors import google

    asked = []

    def handler(req):
        asked.append(req.url.path)
        return httpx.Response(200, json={"values": [["Task"], *[[f"t{i}"] for i in range(900)]]})

    monkeypatch.setattr(google, "client", lambda ws: httpx.Client(transport=httpx.MockTransport(handler)))
    assert len(sheets.read_rows({"sheet_id": "S"})) == 900
    assert "500" not in asked[0]


@pytest.mark.parametrize("raw", ["2 weeks", "3 days", "~2 weeks", "1-2 weeks", "10d", "2 sprints", "in 3 weeks"])
def test_a_length_of_time_is_unreadable_not_a_date(raw):
    assert parse_due(raw, TODAY) is None
    t = normalize_rows(rows({"Task": "X", "Owner": "Demo Writer", "Due": raw, "Status": "in progress"}), PEOPLE, TODAY)[0]
    assert any("unreadable" in p for p in needs_attention(t))  # so a person hears about it


def test_day_first_sheets_are_recognised_from_their_own_dates():
    dmy = [{"ID": "T-1", "Task": "A", "Due": "25/11/2026", "Owner": "Demo Writer"}, {"ID": "T-2", "Task": "B", "Due": "5/11/2026", "Owner": "Demo Developer"}]
    due = {t.id: t.due for t in normalize_rows(rows(*dmy), PEOPLE, TODAY)}
    assert due == {"T-1": date(2026, 11, 25), "T-2": date(2026, 11, 5)}
    mdy = [{"ID": "T-1", "Task": "A", "Due": "11/25/2026", "Owner": "Demo Writer"}, {"ID": "T-2", "Task": "B", "Due": "5/11/2026", "Owner": "Demo Developer"}]
    assert {t.due for t in normalize_rows(rows(*mdy), PEOPLE, TODAY)} == {date(2026, 11, 25), date(2026, 5, 11)}


def test_a_blank_people_row_does_not_break_the_run(demo_ws):
    db.execute("INSERT INTO people (workspace_id, name, email, role) VALUES (%s,'','','team'), (%s,'  ',NULL,'team')", (demo_ws, demo_ws))
    assert all(p.name.strip() for p in workspace.people(demo_ws))
    s = runs.execute_run(runs.create_run(demo_ws, "replay"), "replay", "demo")
    assert s["drafted"] == 3
    blank = [*PEOPLE, Person(name=" ")]
    assert normalize_rows(rows({"Task": "X", "Owner": "Demo Writer", "Due": "Nov 20"}), blank, TODAY)[0].owner == "Demo Writer"


# ---- what may be drafted ----

TASKS = normalize_rows(rows(
    {"ID": "T-1", "Task": "Copy", "Owner": "Demo Writer", "Due": "2026-11-20", "Status": "todo"},
    {"ID": "T-2", "Task": "Logo", "Owner": "Demo Developer", "Due": "2026-11-20", "Status": "todo"}), PEOPLE, TODAY)
CTX = Context(workspace_id="w", as_of=TODAY, rows=[], threads=[], people=PEOPLE)
BODY = "Hi there, this was due on 20 Nov. When can we expect it?"


def draft(tool="draft_followup_email", drafted=frozenset(), **kw):
    args = {"task_ids": ["T-1"], "to_name": "Demo Writer", "subject": "S", "body": BODY, "reason": "Overdue.", **kw}
    return validate_draft(tool, args, CTX, TASKS, drafted)


def test_a_follow_up_only_covers_its_recipients_own_tasks():
    with pytest.raises(ToolError, match="T-2"):
        draft(task_ids=["T-1", "T-2"])


def test_a_first_name_is_accepted_but_a_different_surname_is_not():
    ctx = CTX.model_copy(update={"people": [Person(name="Writer Demo", email="p@x.example"), *PEOPLE[1:]]})
    tasks = [TASKS[0].model_copy(update={"owner": "Writer Demo"})]

    def to(name):
        args = {"task_ids": ["T-1"], "to_name": name, "subject": "S", "body": BODY, "reason": "Overdue."}
        return validate_draft("draft_followup_email", args, ctx, tasks, frozenset()).to_name

    assert to("writer") == "Writer Demo"
    for name in ("Writer Stranger", "Demo"):  # another surname, or a first word several people share
        with pytest.raises(ToolError, match="not a known contact"):
            to(name)


def test_two_clients_can_each_get_an_update_about_the_same_task(monkeypatch):
    monkeypatch.setattr(TASKS[0], "waiting_on_client", True)  # so an update is due
    one = draft("draft_stakeholder_update", to_name="Demo Customer")
    done = frozenset({(one.kind, "T-1", one.to_name)})
    assert draft("draft_stakeholder_update", done, to_name="Demo Buyer").to_name == "Demo Buyer"
    with pytest.raises(ToolError, match="Already drafted"):
        draft("draft_stakeholder_update", done, to_name="Demo Customer")


def test_a_subject_is_always_one_line():
    assert draft(subject="Copy\r\nBcc: everyone@x.example\n\n now").subject == "Copy Bcc: everyone@x.example now"
