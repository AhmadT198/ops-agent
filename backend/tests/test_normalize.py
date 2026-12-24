from datetime import date

import pytest

from opsagent.connectors.fixtures import load_raw, people, render_rows
from opsagent.models import Person
from opsagent.tools.normalize import normalize_rows, normalize_status, overdue, parse_due, resolve_owner

TODAY = date(2026, 11, 28)  # a Saturday


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2026-11-20", date(2026, 11, 20)),
        ("25/11/2026", date(2026, 11, 25)),  # unambiguous D/M
        ("11/25", date(2026, 11, 25)),
        ("Nov 23", date(2026, 11, 23)),
        ("Wed Dec 02", date(2026, 12, 2)),
        ("EOW", date(2026, 12, 4)),
        ("end of month", date(2026, 11, 30)),
        ("TBD", None),
        ("", None),
        ("whenever", None),
    ],
)
def test_parse_due(raw, expected):
    assert parse_due(raw, TODAY) == expected


def test_yearless_date_near_new_year_means_last_december():
    assert parse_due("Dec 28", date(2027, 1, 3)) == date(2026, 12, 28)


@pytest.mark.parametrize(
    "raw,expected",
    [("Done ✅", "done"), ("complete", "done"), ("Blocked – waiting on client", "blocked"), ("waiting", "waiting"),
     ("In progress", "in_progress"), ("WIP", "in_progress"), ("not started", "todo"), ("", "todo")],
)
def test_status(raw, expected):
    assert normalize_status(raw) == expected


PEOPLE = [Person(name="Demo Writer", email="p@x.example"), Person(name="Demo Developer", email="s@x.example"),
          Person(name="Demo Designer", email="sp@x.example"), Person(name="Demo Customer", email="d@x.example", role="client")]


@pytest.mark.parametrize(
    "raw,status,names",
    [("Demo Writer", "resolved", ["Demo Writer"]), ("Client - Demo Customer", "resolved", ["Demo Customer"]),
     ("Demo D.", "ambiguous", ["Demo Developer", "Demo Designer"]), ("Demo Dev.", "resolved", ["Demo Developer"]),
     ("Demo Writer / Demo Dev.", "ambiguous", ["Demo Writer", "Demo Developer"]), ("", "missing", []), ("Demo Stranger", "unknown", []),
     ("Demo", "ambiguous", ["Demo Writer", "Demo Developer", "Demo Designer", "Demo Customer"])],
)
def test_resolve_owner(raw, status, names):
    st, cands = resolve_owner(raw, PEOPLE)
    assert st == status
    assert [c.name for c in cands] == names


def test_demo_fixture_has_exactly_three_overdue():
    spec = load_raw("demo")
    tasks = normalize_rows(render_rows(spec, TODAY), people(spec), TODAY)
    assert [t.id for t in overdue(tasks)] == ["T-101", "T-102", "T-103"]
    t103 = next(t for t in tasks if t.id == "T-103")
    assert t103.waiting_on_client and t103.owner == "Demo Customer"


def test_gmail_reads_only_threads_with_known_contacts():
    from opsagent.connectors.gmail import contacts_query

    q = contacts_query(["Customer@Client.example", "photographer@photo.example", "", "not an email"])
    assert q == ("newer_than:14d {from:customer@client.example to:customer@client.example cc:customer@client.example "
                 "from:photographer@photo.example to:photographer@photo.example cc:photographer@photo.example} -in:chats")
    assert contacts_query([]) is None  # no contacts: read nothing at all


def test_note_that_duplicates_a_followup_is_refused():
    from datetime import date

    import pytest

    from opsagent.models import Context, Person, TrackerRow
    from opsagent.tools.agent_tools import ToolError, validate_draft
    from opsagent.tools.normalize import normalize_rows

    people = [Person(name="Demo Writer", email="writer@x.example", role="team")]
    ctx = Context(workspace_id="w", as_of=date(2026, 11, 28), rows=[], threads=[], people=people,
                  feedback=[], agency_name="A", sender_name="J")
    rows = [TrackerRow(row=2, cells={"ID": "T-2", "Task": "Hero copy", "Owner": "Demo Writer", "Due": "2026-11-20", "Status": "in progress"})]
    tasks = normalize_rows(rows, people, date(2026, 11, 28))
    note = {"task_ids": ["T-2"], "subject": "Note", "body": "T-2 is overdue, please check in with Demo Writer.", "reason": "Overdue."}
    assert validate_draft("create_task_note", note, ctx, tasks).kind == "task_note"  # alone: fine
    with pytest.raises(ToolError, match="already has a follow-up"):
        validate_draft("create_task_note", note, ctx, tasks, frozenset({("followup_email", "T-2", "Demo Writer")}))
    fu = {"task_ids": ["T-2"], "to_name": "Demo Writer", "subject": "Hero copy",
          "body": "Hi Demo Writer, the hero copy was due on 20 Nov. When can we expect it?", "reason": "Overdue."}
    assert validate_draft("draft_followup_email", fu, ctx, tasks).kind == "followup_email"
    with pytest.raises(ToolError, match="Already drafted"):  # the model repeating itself
        validate_draft("draft_followup_email", fu, ctx, tasks, frozenset({("followup_email", "T-2", "Demo Writer")}))
