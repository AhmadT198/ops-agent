"""Deterministic normalisation of messy tracker rows.

Deciding *which* tasks are overdue is a fact, not a judgement: due date before today, and not done.
Code reads the dates, and never guesses. A date that isn't clear is unread, and a person is told.
Where a cell holds a date that code can't settle on ("was Dec 18, now Dec 28"), a model may pick one
of the dates written there (see tools.date_reader); it can't bring in one of its own.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from difflib import get_close_matches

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


_SLASH = re.compile(r"^\s*(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{2,4}))?\s*$")


_WEEKDAYS = {n: i for i, names in enumerate((
    ("monday", "mon"), ("tuesday", "tue", "tues"), ("wednesday", "wed", "weds"), ("thursday", "thu", "thur", "thurs"),
    ("friday", "fri"), ("saturday", "sat"), ("sunday", "sun"))) for n in names}
_LEAD = re.compile(r"^(?:(?:by|on|due|before|for|until|til|till)\s+)+")
_PART_OF_DAY = re.compile(r"\s+(?:eod|cob|am|pm|morning|noon|midday|afternoon|evening|night|end of day)$")


def relative_due(raw: str, anchor: date) -> date | None:
    """A date written relative to the day it was typed ("EOW", "by Friday"), read from `anchor`.
    None if the text isn't relative. A bare or "next" weekday is the nearest one it can mean."""
    s = " ".join(_tidy(raw).replace(".", " ").split())
    s = _PART_OF_DAY.sub("", _LEAD.sub("", s))
    s = re.sub(r"^(?:eod|cob|end of day) (?=\S)", "", s)  # "EOD Friday"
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


_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
           "december")
_MONTH_NO = {**{m: i for i, m in enumerate(_MONTHS, 1)}, **{m[:3]: i for i, m in enumerate(_MONTHS, 1)}, "sept": 9}
_MON = "(?P<mon>" + "|".join(sorted(_MONTH_NO, key=len, reverse=True)) + r")\.?"
_DAY = r"(?P<day>\d{1,2})(?:st|nd|rd|th)?"
_NOTE = re.compile(r"\s*(?:\((?:tentative|tbc|confirmed|est|estimate|approx|firm|final|latest)\.?\)|[-–—] ?(?:tentative|tbc|confirmed|firm|final))$")
_TIME = re.compile(r"[ t]+(?:at )?(?:\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\s*(?:am|pm)?|\d{1,2}\s*(?:am|pm))(?:\s*(?:z|utc|[+-]\d{2}:?\d{2}))?$")
_WEEKDAY = re.compile(r"^(" + "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) + r")\b[.,]*\s+(?=\S)")
_SHAPES = tuple(re.compile(p) for p in (
    rf"(?P<year>\d{{4}})[-/. ]{_MON}[-/. ]{_DAY}",
    rf"{_DAY}(?: of)?[-/. ]*{_MON}(?:,? ?(?P<year>\d{{4}})|[-/. ](?P<year4>\d{{4}})|[-/. ]'?(?P<yy>\d{{2}}))?",
    rf"{_MON}[-/. ]*{_DAY}(?:,? ?(?P<year>(?:19|20)\d{{2}})|[-/. ](?P<year4>\d{{4}})|,? '(?P<yy>\d{{2}}))?",
))
_RANGES = tuple(re.compile(p) for p in (  # in one month; the last day is the deadline
    rf"{_MON} ?(?P<first>\d{{1,2}})(?:st|nd|rd|th)? ?(?:-|–|to) ?{_DAY}(?:,? (?P<year>20\d{{2}}))?",
    rf"(?P<first>\d{{1,2}})(?:st|nd|rd|th)? ?(?:-|–|to) ?{_DAY} ?{_MON}(?: (?P<year>20\d{{2}}))?",
))
_NUMERIC = re.compile(r"(\d{4})([-/.])(\d{1,2})\2(\d{1,2})|(20\d{2})(\d{2})(\d{2})")
MAX_YEARS_AWAY = 5  # further off is a typing slip, not a deadline
_NO_DATE = {"tbd", "tbc", "?", "n/a", "na", "none", "-", "–", "—"}


def _tidy(raw: str) -> str:
    s = " ".join(raw.lower().split()).strip(" ?!~✅☑✔.,\ufe0f")
    return _NOTE.sub("", s).strip(" ?!~")


def no_date_given(raw: str) -> bool:
    """Blank, or a way of saying there is no date yet. That is not the same as one that can't be read."""
    return raw.strip().lower() in _NO_DATE | {""}


def _make(year: int | None, month: int, day: int, as_of: date) -> date | None:
    """None if there is no such day, or it is absurdly far off. Without a year, the nearest one."""
    try:
        d = date(year or as_of.year, month, day)
    except ValueError:
        if year or (month, day) != (2, 29):
            return None
        d = date(as_of.year, 2, 28)
    d = d if year else _fix_year(d, as_of)
    return d if abs(d.year - as_of.year) <= MAX_YEARS_AWAY else None


def _slash(m: re.Match[str], as_of: date, date_order: str) -> date | None:
    a, b, y = int(m.group(1)), int(m.group(2)), m.group(3)
    if a > 12 >= b:
        day, month = a, b  # can only be day first
    elif b > 12 >= a or a == b:
        month, day = a, b
    elif date_order:
        month, day = (a, b) if date_order == "MDY" else (b, a)
    else:
        return None  # "5/11", and nothing in the sheet says which way round it is written
    return _make((int(y) + 2000 if len(y) == 2 else int(y)) if y else None, month, day, as_of)


def parse_due(raw: str, as_of: date, date_order: str = "MDY", anchor: date | None = None) -> date | None:
    """Parse a human-written date. Returns None unless the text clearly says one day: every number and
    word in it has to be accounted for, so "18", "December" and "Dec 18 or 19" are not dates.

    `as_of` supplies a missing year. `date_order` "" means the sheet doesn't show whether it writes
    month or day first. `anchor` is the day relative words count from: the day the text first appeared,
    when that is known. Counting from today instead would move the deadline along with the calendar,
    and it would never be missed."""
    if no_date_given(raw):
        return None
    rel = relative_due(raw, min(anchor or as_of, as_of))
    if rel is not None:
        return rel
    s = _TIME.sub("", _PART_OF_DAY.sub("", _LEAD.sub("", _tidy(raw)))).strip(" ,")
    m = _WEEKDAY.match(s)
    weekday = _WEEKDAYS[m.group(1)] if m else None
    if m:
        s = s[m.end():]
    d = _one_date(s, as_of, date_order)
    if d and weekday is not None and d.weekday() != weekday:
        return None  # "Mon Dec 18" when the 18th is a Friday: one of the two is wrong
    return d


def _one_date(s: str, as_of: date, date_order: str) -> date | None:
    if m := _NUMERIC.fullmatch(s):
        y, mo, d = (m.group(1), m.group(3), m.group(4)) if m.group(1) else (m.group(5), m.group(6), m.group(7))
        return _make(int(y), int(mo), int(d), as_of)
    if m := _SLASH.match(s):
        # "10.30" is as likely a time or a number as a date
        return None if "." in s and not m.group(3) else _slash(m, as_of, date_order)
    for shape in _SHAPES:
        if m := shape.fullmatch(s):
            g = m.groupdict()
            year = g.get("year") or g.get("year4") or (f"20{g['yy']}" if g.get("yy") else None)
            return _make(int(year) if year else None, _MONTH_NO[g["mon"]], int(g["day"]), as_of)
    for span in _RANGES:
        if m := span.fullmatch(s):
            first, last = int(m["first"]), int(m["day"])
            if not first < last or abs(2000 + last - as_of.year) <= 1:  # "Dec 18-26" may be a year
                return None
            return _make(int(m["year"]) if m["year"] else None, _MONTH_NO[m["mon"]], last, as_of)
    return None


_WRITTEN_NUMBERS = re.compile(r"(?P<iso>\d{4}-\d{1,2}-\d{1,2})|(?<![\d/])\d{1,2}/\d{1,2}(?:/\d{2,4})?(?![\d/])")
_WRITTEN_WORDS = re.compile(
    r"(?<![a-z])(?P<m1>[a-z]{3,})\.? ?(?P<d1>\d{1,2})(?:st|nd|rd|th)?(?![\d:])(?:,? (?P<y1>20\d{2}))?"
    r"(?: ?(?P<sep>-|–|or|to|&) ?(?P<also>\d{1,2})(?:st|nd|rd|th)?(?![\d:/]| ?[a-z]))?|"
    r"(?<![\d:])(?P<d2>\d{1,2})(?:st|nd|rd|th)?(?: of)?[ \-]?(?P<m2>[a-z]{3,})(?:,? (?P<y2>20\d{2}))?")
_DAY_NAMES = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
_DAY_BEFORE = re.compile(rf"\b({_DAY_NAMES})[.,]? ?$")
# Left over once the dates are taken out, any of these means the text says more about time than its dates do.
_TIME_LEFT = re.compile(
    rf"\d|\b(?:{_DAY_NAMES}|{'|'.join(_MONTH_NO)}|q[1-4]|days?|weeks?|wks?|months?|mid|early|late|beginning|end|eod|eow|eom|cob|"
    r"today|tonight|tomorrow|tmrw|yesterday|next|after|since|start\w*)\b")


def _month_like(word: str) -> int | None:
    """The month a word names, allowing for a slip: "Decmber", "Dce"."""
    if word in _MONTH_NO:
        return _MONTH_NO[word]
    if len(word) == 3:
        near = [m for m in _MONTHS if sorted(m[:3]) == sorted(word)]
    else:
        near = get_close_matches(word, _MONTHS, n=2, cutoff=0.85)
    return _MONTH_NO[near[0]] if len(near) == 1 else None


def dates_written(raw: str, as_of: date, date_order: str = "") -> list[date]:
    """The dates a text mentions, for when it doesn't clearly say one. Empty unless they are all of them:
    "Dec 18 → 28" or "Dec 18, now Friday" must not come back as just Dec 18, the date that no longer holds."""
    text = " ".join(raw.lower().split())
    found: list[date] = []
    left = ""  # what is not part of a date
    pos = 0

    def take(start: int, days: list[date | None]) -> bool:
        """Accept these dates, unless one doesn't exist or the weekday in front of it is another day's."""
        nonlocal left
        before = left + text[pos:start]
        if m := _DAY_BEFORE.search(before):
            if days[0] is None or days[0].weekday() != _WEEKDAYS[m.group(1)]:
                return False
            before = before[:m.start()]
        found.extend(d for d in days if d)
        left = before + "|"
        return None not in days

    while pos < len(text):
        number, words = _WRITTEN_NUMBERS.search(text, pos), _WRITTEN_WORDS.search(text, pos)
        # "from 12/18": the word branch would swallow the 12
        if number and (not words or number.start() < words.end()):
            if number["iso"]:
                y, mo, d = map(int, number["iso"].split("-"))
                day = _make(y, mo, d, as_of)
            else:
                pair = _SLASH.match(number.group())
                day = _slash(pair, as_of, date_order) if pair else None
            if not take(number.start(), [day]):
                return []
            pos = number.end()
        elif words:
            month = _month_like(words["m1"] or words["m2"])
            if not month:  # "now 28 Dec": go on from the number, which may start a date of its own
                stop = words.start("d1") if words["m1"] else words.end("d2")
                left += text[pos:stop]
                pos = stop
                continue
            if words["also"] and words["sep"] in "-–" and abs(2000 + int(words["also"]) - as_of.year) <= 1:
                return []  # "Dec 18-26": the 26th, or 2026?
            year = words["y1"] or words["y2"]
            if not take(words.start(), [_make(int(year) if year else None, month, int(d), as_of)
                                        for d in (words["d1"] or words["d2"], words["also"]) if d]):
                return []
            pos = words.end()
        else:
            break
    left += text[pos:]
    return [] if _TIME_LEFT.search(left) else sorted(set(found))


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
    us how to read "5/11" in the same sheet. With no evidence, or as much for each: "", nobody knows."""
    dmy = mdy = 0
    for r in rows:
        m = _SLASH.match(cell(r, "due"))
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            dmy += a > 12 >= b
            mdy += b > 12 >= a
    return "DMY" if dmy > mdy else "MDY" if mdy > dmy else ""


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
    anchors: dict[str, date] | None = None, picked: dict[str, date] | None = None,
) -> list[Task]:
    """`anchors`: when each relative due date was first seen, by `task_key` (see workspace.due_anchors).
    `picked`: due text -> the date a model picked in it, used only where code can't read the text."""
    date_order = infer_date_order(rows) if date_order is None else date_order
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
        by_ai = due is None and due_raw in (picked or {})
        if by_ai:
            due = (picked or {})[due_raw]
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
                due_by_ai=by_ai,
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
