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
    "title": ("task", "task name", "title", "item", "deliverable", "name"),
    "owner": ("owner", "assignee", "assigned to", "who", "responsible"),
    "due": ("due", "due date", "deadline", "due by", "target date", "eta", "date"),
    "status": ("status", "state", "progress"),
    "client": ("client", "account", "customer", "project"),
    "notes": ("notes", "comments", "comment", "details"),
}

# Whole words only: "incomplete" and "not live yet" must not read as complete or live.
_DONE = re.compile(
    r"\b(done|completed?|shipped|closed|finished|delivered|live|cancell?ed|won'?t (?:do|fix))\b|✅|☑|✔", re.IGNORECASE
)
# Anything that says the work isn't there yet wins over a done word. Wrongly open costs a person one
# glance at a draft; wrongly done hides an overdue task.
_NOT_DONE = re.compile(
    r"\b(not|never|isn'?t|hasn'?t|won'?t be|can'?t|almost|nearly|mostly|partly|partially|partial|half|part|some|soon|"
    r"until|when|once|if|to be|will be|should be|going|go|ready to|needs?|awaiting|waiting|pending|blocked|stuck|on hold|"
    r"in review|for review|under review|in progress|left|remaining|except|undone|unfinished|incomplete|target|eta)\b|\?",
    re.IGNORECASE,
)
_PERCENT = re.compile(r"(\d{1,3})\s*%")
_BLOCKED = ("blocked", "stuck", "on hold")
_WAITING = ("waiting", "pending", "awaiting")
_TODO = ("todo", "to do", "not started", "backlog", "planned", "")
_PROGRESS = ("progress", "wip", "doing", "started", "underway", "review", "in review")

_CLIENT = re.compile(r"\b(?:client|customer)\b(?![ -]?side)|\btheir side\b|\bon them\b", re.IGNORECASE)


def cell(row: TrackerRow, field: str) -> str:
    """The value of a field. Aliases are in order of preference, so "Due date" wins over a "Date"
    column that happens to come first."""
    by_header: dict[str, str] = {}
    for key, value in row.cells.items():
        by_header.setdefault(" ".join(key.lower().split()), (value or "").strip())
    found = [by_header[a] for a in COLUMN_ALIASES[field] if a in by_header]
    return next((v for v in found if v), "")


class TrackerError(Exception):
    """The sheet can't be read as a tracker. Says what to fix; never treated as "no tasks"."""


def check_columns(rows: list[TrackerRow]) -> None:
    if not rows:
        return
    headers = {" ".join(k.lower().split()) for r in rows for k in r.cells}
    missing = [f for f in ("title", "due") if not headers & set(COLUMN_ALIASES[f])]
    if missing:
        wanted = " and ".join(f"a {'Task' if f == 'title' else 'Due'} column" for f in missing)
        raise TrackerError(
            f"The tracker has no header row with {wanted}, so nothing in it can be checked. "
            f"Headers found in row 1: {', '.join(sorted(h for h in headers if h)) or 'none'}."
        )


def normalize_status(raw: str) -> str:
    s = raw.strip().lower().replace("’", "'")
    if s.startswith(("not started", "not yet", "no progress")):
        return "todo"
    pct = _PERCENT.search(s)
    unfinished = bool(_NOT_DONE.search(s)) or (pct is not None and int(pct.group(1)) < 100)
    if (_DONE.search(s) or pct) and not unfinished:
        return "done"
    if any(k in s for k in _BLOCKED):
        return "blocked"
    if any(k in s for k in _WAITING):
        return "waiting"
    if any(k in s for k in _PROGRESS) or pct or _DONE.search(s):  # "50%", "almost done"
        return "in_progress"
    if s in _TODO:
        return "todo"
    return "unknown"


_DURATION = re.compile(r"^(?:~|about |approx\.? |in )?\d+(?:\s*-\s*\d+)?\s*(?:h|hours?|d|days?|wks?|w|weeks?|months?|mo|sprints?)$")
_SLASH = re.compile(r"^\s*(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{2,4}))?\s*$")


_WEEKDAYS = {n: i for i, names in enumerate((
    ("monday", "mon"), ("tuesday", "tue", "tues"), ("wednesday", "wed", "weds"), ("thursday", "thu", "thur", "thurs"),
    ("friday", "fri"), ("saturday", "sat"), ("sunday", "sun"))) for n in names}
_LEAD = re.compile(r"^(?:(?:by|on|due|before|for|until|til|till)\s+)+")
_PART_OF_DAY = re.compile(r"\s+(?:eod|cob|am|pm|morning|noon|midday|afternoon|evening|night|end of day)$")


def relative_due(raw: str, anchor: date) -> date | None:
    """A date written relative to the day it was typed ("EOW", "by Friday"), read from `anchor`.
    None if the text isn't relative. A bare or "next" weekday is the nearest one it can mean."""
    s = " ".join(raw.lower().replace(".", " ").strip(" ?!~").split())
    s = _PART_OF_DAY.sub("", _LEAD.sub("", s))
    if s in {"today", "tonight", "eod", "cob", "end of day", "now"}:
        return anchor
    if s in {"tomorrow", "tmrw", "tmr", "tmw"}:
        return anchor + timedelta(days=1)
    if s == "yesterday":
        return anchor - timedelta(days=1)
    friday = anchor + timedelta(days=(4 - anchor.weekday()) % 7)
    if s in {"eow", "end of week", "end of the week", "this week"}:
        return friday
    if s in {"next week", "end of next week"}:
        return anchor - timedelta(days=anchor.weekday()) + timedelta(days=11)  # Friday of next week
    if s in {"eom", "end of month", "end of the month", "this month"}:
        return _month_end(anchor)
    if s in {"next month", "end of next month"}:
        return _month_end(_month_end(anchor) + timedelta(days=1))
    m = re.fullmatch(r"(?:(this|next|coming|this coming|last) )?([a-z]+)", s)
    if m and m.group(2) in _WEEKDAYS:
        ahead = (_WEEKDAYS[m.group(2)] - anchor.weekday()) % 7
        if m.group(1) == "last":
            return anchor + timedelta(days=ahead - 7)
        if m.group(1) == "next" and ahead == 0:
            ahead = 7
        return anchor + timedelta(days=ahead)
    return None


def _month_end(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def parse_due(raw: str, as_of: date, date_order: str = "MDY", anchor: date | None = None) -> date | None:
    """Parse a human-written date. Returns None if unparseable.

    `as_of` supplies a missing year. `anchor` is the day relative words count from: the day the text
    first appeared, when that is known. Counting from today instead would move the deadline along
    with the calendar, and it would never be missed."""
    s = raw.strip()
    if not s or s.lower() in {"tbd", "tbc", "?", "n/a", "na", "-", "—", "asap?"}:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        pass
    low = s.lower().rstrip(".")
    rel = relative_due(s, min(anchor or as_of, as_of))
    if rel is not None:
        return rel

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

    # "2 weeks" in a Due column is a length of time, not a date (a parser would read it as 2 weeks
    # ago, or ahead, at a guess). Unreadable is the honest answer, and it reaches a person as a note.
    if _DURATION.match(low):
        return None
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


def infer_date_order(rows: list[TrackerRow]) -> str:
    """Is this sheet written day first or month first? "25/11" can only be day first, and that tells
    us how to read "5/11" in the same sheet. With no evidence, or as much for each, month first."""
    dmy = mdy = 0
    for r in rows:
        m = _SLASH.match(cell(r, "due"))
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            dmy += a > 12 >= b
            mdy += b > 12 >= a
    return "DMY" if dmy > mdy else "MDY"


def task_key(r: TrackerRow) -> str:
    """Identifies a task between runs. Row numbers shift, so without an ID the title has to do."""
    return cell(r, "id") or cell(r, "title").lower() or f"row-{r.row}"


def due_texts(rows: list[TrackerRow], as_of: date) -> dict[str, str | None]:
    """Per task: its due date as written if that is relative, else None."""
    out: dict[str, str | None] = {}
    for r in rows:
        text, key = cell(r, "due"), task_key(r)
        relative = text if relative_due(text, as_of) else None
        out[key] = out.get(key) or relative  # two rows with one ID: a plain date must not erase the other's
    return out


def normalize_rows(
    rows: list[TrackerRow], people: list[Person], as_of: date, date_order: str | None = None,
    anchors: dict[str, date] | None = None,
) -> list[Task]:
    """`anchors`: when each relative due date was first seen, by `task_key` (see workspace.due_anchors)."""
    date_order = date_order or infer_date_order(rows)
    people = [p for p in people if p.name.strip()]
    tasks: list[Task] = []
    seen: set[str] = set()
    for r in rows:
        title = cell(r, "title")
        if not title:
            # Blank and separator rows are common in hand-kept sheets. A row with a date and an owner or
            # status is real work that someone forgot to name.
            if not (cell(r, "due") and (cell(r, "owner") or cell(r, "status"))):
                continue
            title = f"(untitled, row {r.row})"
        task_id = cell(r, "id") or f"row-{r.row}"
        if task_id in seen:  # a copied row: without its own ID, one of the two would vanish
            task_id = f"{task_id}-row{r.row}"
        seen.add(task_id)
        owner_raw = cell(r, "owner")
        due_raw = cell(r, "due")
        status_raw = cell(r, "status")
        status = normalize_status(status_raw)
        owner_status, cands = resolve_owner(owner_raw, people)
        owner = cands[0] if owner_status == "resolved" else None
        anchor = (anchors or {}).get(task_key(r)) if relative_due(due_raw, as_of) else None
        due = parse_due(due_raw, as_of, date_order, anchor)
        notes = cell(r, "notes")
        # Rules hang on this (who may be written to, who must be asked), so a note can't decide it alone:
        # it may only say what a task is stuck on when the status already says that it is stuck.
        waiting_on_client = (
            (owner is not None and owner.role == "client")
            or bool(_CLIENT.search(status_raw))
            or (status in ("blocked", "waiting") and bool(_CLIENT.search(notes)))
        )
        days_overdue = (as_of - due).days if due and status != "done" and due < as_of else None
        tasks.append(
            Task(
                id=task_id,
                title=title,
                owner_raw=owner_raw,
                owner=owner.name if owner else None,
                owner_email=owner.email if owner else None,
                owner_role=owner.role if owner else None,
                owner_status=owner_status,
                owner_candidates=[c.name for c in cands],
                due_raw=due_raw,
                due=due,
                due_first_seen=anchor,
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
