"""Deterministic normalisation of messy tracker rows.

Deciding *which* tasks are overdue is a fact, not a judgement, so it is never left to
the LLM. The model only decides how to communicate about them.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

import dateparser

from opsagent.models import Person, Task, TrackerRow

# Header aliases seen in real trackers. Matched case-insensitively.
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "id": ("id", "task id", "#", "ref"),
    "title": ("task", "title", "item", "deliverable", "name"),
    "owner": ("owner", "assignee", "assigned to", "who", "responsible"),
    "due": ("due", "due date", "deadline", "eta", "date"),
    "status": ("status", "state", "progress"),
    "client": ("client", "account", "customer", "project"),
    "notes": ("notes", "comments", "comment", "details"),
}

_DONE = ("done", "complete", "completed", "shipped", "closed", "finished", "✅", "delivered", "live")
_BLOCKED = ("blocked", "stuck", "on hold")
_WAITING = ("waiting", "pending", "awaiting")
_TODO = ("todo", "to do", "not started", "backlog", "planned", "")
_PROGRESS = ("progress", "wip", "doing", "started", "underway", "review", "in review")

_CLIENT_HINTS = ("client", "customer", "their side", "on them")


def cell(row: TrackerRow, field: str) -> str:
    aliases = COLUMN_ALIASES[field]
    for key, value in row.cells.items():
        if key.strip().lower() in aliases:
            return (value or "").strip()
    return ""


def normalize_status(raw: str) -> str:
    s = raw.strip().lower()
    if s.startswith(("not started", "not yet", "no progress")):
        return "todo"
    if any(k in s for k in _DONE):
        return "done"
    if any(k in s for k in _BLOCKED):
        return "blocked"
    if any(k in s for k in _WAITING):
        return "waiting"
    if any(k in s for k in _PROGRESS):
        return "in_progress"
    if s in _TODO:
        return "todo"
    return "unknown"


_SLASH = re.compile(r"^\s*(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{2,4}))?\s*$")


def parse_due(raw: str, as_of: date, date_order: str = "MDY") -> date | None:
    """Parse a human-written date relative to `as_of`. Returns None if unparseable."""
    s = raw.strip()
    if not s or s.lower() in {"tbd", "tbc", "?", "n/a", "na", "-", "—", "asap?"}:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        pass
    low = s.lower().rstrip(".")
    if low in {"eow", "end of week", "end of the week", "this week"}:
        return as_of + timedelta(days=(4 - as_of.weekday()) % 7)  # this Friday
    if low in {"eom", "end of month", "end of the month", "this month"}:
        nxt = (as_of.replace(day=28) + timedelta(days=4)).replace(day=1)
        return nxt - timedelta(days=1)

    m = _SLASH.match(s)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), m.group(3)
        if a > 12 and b <= 12:
            day, month = a, b  # unambiguous D/M
        elif b > 12 and a <= 12:
            month, day = a, b  # unambiguous M/D
        else:
            month, day = (a, b) if date_order == "MDY" else (b, a)
        year = (int(y) + 2000 if len(y) == 2 else int(y)) if y else as_of.year
        try:
            d = date(year, month, day)
        except ValueError:
            return None
        return _fix_year(d, as_of) if not y else d

    base = datetime.combine(as_of, datetime.min.time())
    settings = {
        "RELATIVE_BASE": base,
        "DATE_ORDER": date_order,
        "PREFER_DATES_FROM": "current_period",
        "PREFER_DAY_OF_MONTH": "first",
        "RETURN_AS_TIMEZONE_AWARE": False,
    }
    parsed = dateparser.parse(s, settings=settings, languages=["en"])
    if parsed is None:
        return None
    d = parsed.date()
    has_year = bool(re.search(r"\b(19|20)\d{2}\b", s))
    return d if has_year else _fix_year(d, as_of)


def _fix_year(d: date, as_of: date) -> date:
    """A yearless date like 'Dec 28' seen on Jan 3 means last December."""
    if d - as_of > timedelta(days=200):
        return _in_year(d, d.year - 1)
    if as_of - d > timedelta(days=200):
        return _in_year(d, d.year + 1)
    return d


def _in_year(d: date, year: int) -> date:
    try:
        return d.replace(year=year)
    except ValueError:  # 29 Feb in a non-leap year
        return d.replace(year=year, day=28)


_OWNER_SPLIT = re.compile(r"\s*(?:/|,|&|\+|\band\b)\s*", re.IGNORECASE)
_OWNER_NOISE = re.compile(r"\(.*?\)|\b(client|freelance|freelancer|contractor)\b\s*[-:–]?\s*", re.IGNORECASE)


def resolve_owner(raw: str, people: list[Person]) -> tuple[str, list[Person]]:
    """Return (status, candidates). status is resolved | ambiguous | missing | unknown."""
    text = raw.strip()
    if not text or text in {"?", "-", "—", "tbd", "TBD", "unassigned"}:
        return "missing", []
    parts = [p for p in _OWNER_SPLIT.split(text) if p.strip()]
    if len(parts) > 1:
        found = [m for p in parts for m in _match_person(p, people)]
        uniq = list({p.name: p for p in found}.values())
        return "ambiguous", uniq
    matches = _match_person(text, people)
    if len(matches) == 1:
        return "resolved", matches
    if len(matches) > 1:
        return "ambiguous", matches
    return "unknown", []


def _match_person(fragment: str, people: list[Person]) -> list[Person]:
    f = _OWNER_NOISE.sub(" ", fragment).strip().lower().rstrip(".")
    f = re.sub(r"\s+", " ", f)
    if not f:
        return []
    exact = [p for p in people if p.name.lower() == f or (p.email or "").lower() == f]
    if exact:
        return exact
    tokens = f.split()
    out = []
    for p in people:
        first, *rest = p.name.lower().split()
        last = rest[-1] if rest else ""
        if tokens[0] == first and (len(tokens) == 1 or (last and last.startswith(tokens[-1].rstrip(".")))):
            out.append(p)
    return out


def normalize_rows(
    rows: list[TrackerRow], people: list[Person], as_of: date, date_order: str = "MDY"
) -> list[Task]:
    tasks: list[Task] = []
    for r in rows:
        title = cell(r, "title")
        if not title:
            continue  # blank / separator rows are common in hand-kept sheets
        owner_raw = cell(r, "owner")
        due_raw = cell(r, "due")
        status_raw = cell(r, "status")
        status = normalize_status(status_raw)
        owner_status, cands = resolve_owner(owner_raw, people)
        owner = cands[0] if owner_status == "resolved" else None
        due = parse_due(due_raw, as_of, date_order)
        notes = cell(r, "notes")
        waiting_on_client = (owner is not None and owner.role == "client") or any(
            h in (status_raw + " " + notes).lower() for h in _CLIENT_HINTS
        )
        days_overdue = (as_of - due).days if due and status != "done" and due < as_of else None
        tasks.append(
            Task(
                id=cell(r, "id") or f"row-{r.row}",
                title=title,
                owner_raw=owner_raw,
                owner=owner.name if owner else None,
                owner_email=owner.email if owner else None,
                owner_role=owner.role if owner else None,
                owner_status=owner_status,
                owner_candidates=[c.name for c in cands],
                due_raw=due_raw,
                due=due,
                status_raw=status_raw,
                status=status,
                waiting_on_client=waiting_on_client,
                client=cell(r, "client"),
                notes=notes,
                days_overdue=days_overdue,
                row=r.row,
            )
        )
    return tasks


def overdue(tasks: list[Task]) -> list[Task]:
    return [t for t in tasks if t.days_overdue is not None and t.days_overdue > 0]
