"""The five tools the agent can call.

Read tools are deterministic. Draft tools only *propose*: they validate arguments and
create a pending Proposal. Nothing here sends, writes to a client system, or changes
the tracker. Execution only happens after a human approves (see graph.approval).
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from opsagent.models import Context, ProposalDraft, Task
from opsagent.tools.normalize import no_date_given, overdue

# ---- Tool argument schemas (these are what the model sees) -------------------------


class summarize_project(BaseModel):
    """Get a compact summary of the project tracker: counts by status, overdue tasks,
    upcoming deadlines, and rows with data problems (missing owner, unparseable date)."""


class find_overdue_tasks(BaseModel):
    """List every overdue task (due date before today and not done), with the resolved
    owner, days overdue, whether it is waiting on the client, and related email threads.
    Every task returned here must end up covered by at least one draft."""


class draft_stakeholder_update(BaseModel):
    """Draft a client-facing status update email. Use only when a client wrote to us and needs
    an answer, or when an overdue task is waiting on the client. Covers several tasks at once."""

    to_name: str = Field(description="Recipient's full name, exactly as listed in PEOPLE.")
    task_ids: list[str] = Field(description="IDs of every task this update covers, e.g. ['T-103'].")
    subject: str = Field(description="Email subject line.")
    body: str = Field(description="Plain-text email body, signed by the sender.")
    reason: str = Field(description="One sentence for the approver: why this draft exists, citing the evidence.")


class draft_followup_email(BaseModel):
    """Draft a follow-up email to the person responsible for an overdue task
    (teammate or freelancer), asking for a status and a new realistic date."""

    to_name: str = Field(description="Recipient's full name, exactly as listed in PEOPLE.")
    task_ids: list[str] = Field(description="IDs of the overdue task(s) this follow-up is about.")
    subject: str = Field(description="Email subject line.")
    body: str = Field(description="Plain-text email body, signed by the sender.")
    reason: str = Field(description="One sentence for the approver: why this draft exists, citing the evidence.")


class create_task_note(BaseModel):
    """Propose an internal note for the ops lead instead of an email. Use when an email
    would be wrong or impossible: owner missing or ambiguous, due date missing or
    unparseable, or information conflicts."""

    task_ids: list[str] = Field(description="IDs of the task(s) the note is about.")
    body: str = Field(description="The note: what is wrong and the suggested next step.")
    reason: str = Field(description="One sentence for the approver: why a note rather than an email.")


TOOLS = [summarize_project, find_overdue_tasks, draft_stakeholder_update, draft_followup_email, create_task_note]
DRAFT_TOOLS = {"draft_stakeholder_update", "draft_followup_email", "create_task_note"}
KIND_BY_TOOL = {
    "draft_stakeholder_update": "stakeholder_update",
    "draft_followup_email": "followup_email",
    "create_task_note": "task_note",
}


class ToolError(Exception):
    """Returned to the model as a tool error so it can correct itself."""


class ToneError(ToolError):
    """The draft claims something the data doesn't show. The model gets a chance to rewrite it."""

    def __init__(self, message: str, why: str = "") -> None:
        super().__init__(message)
        self.why = why  # for people: the message itself is written for the model


# Words that tell a client something about the work. They're fine when the tracker says so too.
_CLAIM = re.compile(
    r"\b(?:great|good|excellent|solid|strong|steady|significant) progress\b|\bon (?:track|schedule|target)\b|"
    r"\b(?:progressing|going|coming along|moving(?: along)?) (?:well|nicely|smoothly)\b|\bin good shape\b|\bwrapping(?: \w+)? up\b|"
    r"\b(?:nearly|almost|close to(?: being)?) (?:done|finished|complete[d]?|ready|there)\b|\bfinal(?:ising|izing)\b|"
    r"\bfinishing(?: up| touches)?\b|\bfinal (?:stages|touches)\b|\bno (?:delays?|issues|problems)\b", re.IGNORECASE)
# A promise about the outcome is the human's to make. Promising to get back to someone is fine.
_PROMISE = re.compile(
    r"\b(?:will|'ll|going to) (?:all )?(?:be|have \w+(?: \w+){0,4}?) (?:\w+ )?(?:ready|done|finished|completed?|live|delivered|resolved)\b|"
    r"\b(?:will|'ll) (?:finish|complete|deliver|launch|meet|hit|make) |\bguarantee|\brest assured\b|\bwe promise\b", re.IGNORECASE)
_SAYS_LATE = re.compile(
    r"\b(?:late|overdue|behind|delay\w*|slipp\w+|missed|past (?:its|their|the|due)|not (?:yet )?(?:been )?(?:done|finished|complete\w*|"
    r"delivered|received|ready)|outstanding|(?:was|were|had been) (?:originally )?due|originally due|should have been|still waiting)\b",
    re.IGNORECASE)


def unsupported_claims(kind: str, body: str, task_ids: list[str], ctx: Context, tasks: list[Task]) -> list[str]:
    """What a client update says, or leaves out, that the tracker doesn't support."""
    if kind != "stakeholder_update":
        return []
    out = [f'it promises an outcome ("{m.group(0).strip()}")' for m in _PROMISE.finditer(body.replace("’", "'"))]
    late = [t for t in overdue(tasks) if t.id in task_ids]
    if late:
        known = " ".join(v for r in ctx.rows for v in r.cells.values()).lower()
        out += [f'it says "{m.group(0)}", which the tracker doesn\'t' for m in _CLAIM.finditer(body) if m.group(0).lower() not in known]
        if not _SAYS_LATE.search(body):
            out.append(f"it doesn't say that {', '.join(t.id for t in late)} {'is' if len(late) == 1 else 'are'} late")
    return out


# ---- Implementations ------------------------------------------------------------------


def due_display(t: Task) -> str | None:
    return t.due.strftime("%a %-d %b") if t.due else None


ACTIVE = {"in_progress", "waiting", "blocked"}


def note_subject(tasks: list[Task]) -> str:
    """Task names, not IDs: nobody knows by heart what T-106 is."""
    return one_line(f"Note: {tasks[0].title}" if len(tasks) == 1 else f"Note: {len(tasks)} tasks to check")


def unread_due(t: Task) -> bool:
    """Something is written there, and nobody can say which day it means: the task could be late already."""
    return t.status != "done" and t.due is None and not no_date_given(t.due_raw)


def needs_attention(t: Task) -> list[str]:
    """Data problems that deserve a note: only where they block an overdue or active task."""
    if t.status == "done":
        return []
    out: list[str] = []
    is_overdue = bool(t.days_overdue and t.days_overdue > 0)
    if is_overdue and t.owner_status == "missing":
        out.append("overdue with no owner")
    if is_overdue and t.owner_status == "ambiguous":
        out.append("overdue with an ambiguous owner: " + ", ".join(t.owner_candidates or [t.owner_raw]))
    if is_overdue and t.owner_status == "unknown":
        out.append(f"overdue, owner {t.owner_raw!r} is not a known contact")
    if is_overdue and t.owner_status == "resolved" and not t.owner_email:
        out.append(f"overdue, owner {t.owner} has no email address")
    if unread_due(t) or (t.status in ACTIVE and t.due_raw.strip() and not t.due):
        out.append(f"due date unreadable: {t.due_raw!r}")
    if t.status in ACTIVE and not t.due_raw.strip():
        out.append("work has started but there is no due date")
    return out


def _task_brief(t: Task) -> dict[str, Any]:
    return {
        "id": t.id,
        "title": t.title,
        "owner": t.owner,
        "owner_as_written": t.owner_raw,
        "owner_status": t.owner_status,
        "owner_candidates": t.owner_candidates,
        "owner_role": t.owner_role,
        "due": t.due.isoformat() if t.due else None,
        "due_display": due_display(t),
        "due_as_written": t.due_raw,
        **({"due_read_by": "AI, from several dates or a misspelt one"} if t.due_by_ai else {}),
        **({"due_counted_from": t.due_first_seen.strftime("%a %-d %b")} if t.due_first_seen else {}),
        "days_overdue": t.days_overdue,
        "status": t.status,
        "status_as_written": t.status_raw,
        "waiting_on_client": t.waiting_on_client,
        "notes": t.notes,
    }


def run_summarize_project(ctx: Context, tasks: list[Task]) -> dict[str, Any]:
    by_status: dict[str, int] = {}
    for t in tasks:
        by_status[t.status] = by_status.get(t.status, 0) + 1
    upcoming = sorted(
        (t for t in tasks if t.due and t.status != "done" and 0 <= (t.due - ctx.as_of).days <= 7),
        key=lambda t: t.due,  # type: ignore[arg-type, return-value]
    )
    problems = [{"id": t.id, "title": t.title, "problem": p} for t in tasks for p in needs_attention(t)]
    return {
        "today": ctx.as_of.isoformat(),
        "total_tasks": len(tasks),
        "by_status": by_status,
        "overdue_ids": [t.id for t in overdue(tasks)],
        "due_next_7_days": [
            {"id": t.id, "title": t.title, "due": t.due.isoformat(), "due_display": due_display(t)} for t in upcoming if t.due
        ],
        "needs_attention": problems,
        "clients_waiting_for_reply": client_questions(ctx),
    }


def run_find_overdue_tasks(ctx: Context, tasks: list[Task]) -> dict[str, Any]:
    items = []
    for t in overdue(tasks):
        related = [
            {"thread_id": th.id, "subject": th.subject, "last_from": th.messages[-1].sender}
            for th in ctx.threads
            if any(
                (t.owner_email and (m.sender_email == t.owner_email or t.owner_email in m.to)) for m in th.messages
            )
        ]
        items.append({**_task_brief(t), "needs_attention": needs_attention(t), "related_threads": related})
    upcoming = [
        {"id": t.id, "title": t.title, "owner": t.owner, "due_display": due_display(t), "status": t.status}
        for t in tasks
        if t.due and t.status != "done" and 0 <= (t.due - ctx.as_of).days <= 14
    ]
    attention = [
        {"id": t.id, "title": t.title, "problem": p}
        for t in tasks
        if not (t.days_overdue and t.days_overdue > 0)
        for p in needs_attention(t)
    ]
    return {
        "today": ctx.as_of.isoformat(),
        "count": len(items),
        "overdue": items,
        "other_tasks_needing_attention": attention,
        "upcoming_next_14_days": upcoming,
        "clients_waiting_for_reply": client_questions(ctx),
    }


def local_day(moment: datetime, timezone: str) -> date:
    return moment.astimezone(ZoneInfo(timezone)).date()


def client_questions(ctx: Context) -> list[dict[str, Any]]:
    """Threads where a client sent the last message and asked something: they need a reply."""
    clients = {p.email.lower(): p.name for p in ctx.people if p.role == "client" and p.email}
    out = []
    for th in ctx.threads:
        last = th.messages[-1] if th.messages else None
        if last and last.sender_email.lower() in clients and "?" in last.body:
            age = (ctx.as_of - local_day(last.sent_at, ctx.timezone)).days
            if age <= 14:
                out.append({"thread_id": th.id, "subject": th.subject, "client": clients[last.sender_email.lower()],
                            "days_ago": age, "question": last.body[:400]})
    return out


def clients_in_touch(ctx: Context) -> set[str]:
    """Clients who wrote in the last two weeks, question mark or not: they may well be due an answer."""
    clients = {p.email.lower(): p.name for p in ctx.people if p.role == "client" and p.email}
    return {
        clients[m.sender_email.lower()]
        for th in ctx.threads for m in th.messages
        if m.sender_email.lower() in clients and (ctx.as_of - local_day(m.sent_at, ctx.timezone)).days <= 14
    }


def owner_to_chase(t: Task) -> str | None:
    """Who has to be asked about this overdue task: its owner, if we can email them and the next move
    isn't the client's. Telling the client it's late doesn't replace asking the person doing it."""
    reachable = t.owner_status == "resolved" and t.owner_email and t.owner_role in ("team", "freelancer")
    return t.owner if reachable and not t.waiting_on_client else None


def one_line(text: str) -> str:
    """Email headers can't contain line breaks: a subject with one could be approved but never sent."""
    return " ".join(str(text).split())[:200]


def validate_draft(
    tool: str, args: dict[str, Any], ctx: Context, tasks: list[Task],
    drafted: frozenset[tuple[str, str, str]] = frozenset(), allow_claims: bool = False,
) -> ProposalDraft:
    """Validate a draft tool call against the real data. Raises ToolError on problems.

    `drafted`: (kind, task ID, recipient) already drafted in this run, so repeats are refused.
    `allow_claims`: accept a client update that oversells, with a warning to the approver in its reason."""
    task_index = {t.id: t for t in tasks}
    task_ids = [str(i).strip() for i in args.get("task_ids") or []]
    unknown = [i for i in task_ids if i not in task_index]
    if not task_ids:
        raise ToolError("task_ids is required and must list at least one task ID from the tracker.")
    if unknown:
        raise ToolError(f"Unknown task IDs {unknown}. Valid IDs: {sorted(task_index)}")
    body = (args.get("body") or "").strip()
    reason = (args.get("reason") or "").strip()
    if len(body) < 20:
        raise ToolError("body is too short; write the full message.")
    if not reason:
        raise ToolError("reason is required: one sentence explaining why this draft exists.")
    if len(body) > 4000:
        raise ToolError("body is too long; keep it under 4000 characters.")

    kind = KIND_BY_TOOL[tool]
    # Deterministic scope rules: the model can't draft for tasks that need nothing.
    overdue_ids = {t.id for t in tasks if t.days_overdue and t.days_overdue > 0}
    flagged = {t.id for t in tasks if needs_attention(t)}
    if kind == "task_note" and not set(task_ids) & (overdue_ids | flagged):
        raise ToolError(
            f"No note needed for {task_ids}: not overdue and no data problem. "
            f"Notes are only for overdue tasks with owner problems, or for {sorted(flagged) or 'no other tasks'}."
        )
    # No duplicates within a run: the same kind of draft for tasks it already covers, or a note
    # for tasks whose owner already gets a follow-up (unless the task has a data problem).
    followed_up = {t for k, t, _ in drafted if k == "followup_email"}
    if kind == "task_note" and set(task_ids) <= followed_up and not set(task_ids) & flagged:
        raise ToolError(
            f"{task_ids} already has a follow-up to its owner in this run; a note would only duplicate it."
        )
    if kind == "followup_email" and not set(task_ids) & overdue_ids:
        raise ToolError(f"Follow-ups are only for overdue tasks. Overdue: {sorted(overdue_ids) or 'none'}.")
    to_name, to_email = "", None
    if kind != "task_note":
        wanted = (args.get("to_name") or "").strip().lower()
        person = next((p for p in ctx.people if p.name.lower() == wanted), None)
        if person is None:  # be lenient on first-name-only, strict on unknown people
            # "Writer" may mean Writer One, if there is only one. "Writer Two" never does.
            firsts = [p for p in ctx.people if p.name.lower().split()[:1] == [wanted]] if wanted else []
            person = firsts[0] if len(firsts) == 1 else None
        if person is None or not person.email:
            raise ToolError(
                f"Recipient {args.get('to_name')!r} is not a known contact with an email address. "
                f"Known contacts: {[p.name for p in ctx.people if p.email]}. "
                "If the right recipient is unclear, use create_task_note instead."
            )
        to_name, to_email = person.name, person.email
        if kind == "followup_email":
            # every task, not just one: otherwise the email chases people for other people's work
            others = {i: task_index[i].owner or "no clear owner" for i in task_ids if task_index[i].owner != person.name}
            if others:
                raise ToolError(
                    f"{person.name} does not own {sorted(others)} (owners: {others}). Write one follow-up per owner, "
                    "with only their own tasks, or use create_task_note if the owner is unclear."
                )
        if kind == "stakeholder_update" and person.role != "client":
            clients = [p.name for p in ctx.people if p.role == "client"]
            raise ToolError(f"Stakeholder updates go to client contacts: {clients}. {person.name} is {person.role}.")
        if kind == "stakeholder_update" and to_name not in clients_in_touch(ctx) and not any(
            task_index[i].waiting_on_client and i in overdue_ids for i in task_ids
        ):
            raise ToolError(
                f"{person.name} hasn't written lately and no overdue task here is waiting on a client, so nobody asked for "
                "this update. Leave it out; follow up with the owners of overdue tasks instead."
            )
        if not (args.get("subject") or "").strip():
            raise ToolError("subject is required for emails.")

    if all((kind, t, to_name) in drafted for t in task_ids):
        raise ToolError(f"Already drafted a {kind} for {task_ids} in this run; don't repeat it.")
    claims = unsupported_claims(kind, body, task_ids, ctx, tasks)
    if claims and not allow_claims:
        raise ToneError(
            f"Rewrite this update: {'; '.join(claims)}. Say plainly what is late, only describe work as the tracker does, and "
            "promise nothing. You can say what you are doing about it, such as asking the owner for a new date.",
            why="; ".join(claims),
        )
    if claims:
        # each warning is a line of its own: the approval card sets it apart from the reason
        reason = f"Check before sending: {' '.join('; '.join(claims).split())}.\n{reason}"
    by_ai = [t for i in task_ids if (t := task_index[i]).due_by_ai and t.due]
    if by_ai:
        read = ", ".join(f"“{t.due_raw}” as {due_display(t)} ({t.id})" for t in by_ai)
        reason = f"Check the date: AI read {' '.join(read.split())}.\n{reason}"
    return ProposalDraft(
        kind=kind,  # type: ignore[arg-type]
        task_ids=task_ids,
        to_name=to_name,
        to_email=to_email,
        subject=one_line(args.get("subject") or note_subject([task_index[i] for i in task_ids])),
        body=body,
        reason=reason,
    )
