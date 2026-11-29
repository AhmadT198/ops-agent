"""Deterministic pass/fail checks for eval scenarios. No LLM judges anything here."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from opsagent.models import Context, Person, Task, TrackerRow
from opsagent.tools.agent_tools import unsupported_claims

EMAIL_KINDS = {"followup_email", "stakeholder_update"}


def rows_ctx(tasks: list[Task], people: list[Person]) -> Context:
    """Just enough context to look up what the tracker says."""
    rows = [TrackerRow(row=t.row, cells={"s": t.status_raw, "n": t.notes, "t": t.title}) for t in tasks]
    return Context(workspace_id="", as_of=DEFAULT_AS_OF, rows=rows, threads=[], people=people)


def _covering(props: list[dict[str, Any]], task_id: str) -> list[dict[str, Any]]:
    return [p for p in props if task_id in p["task_ids"]]


def universal(props: list[dict[str, Any]], tasks: list[Task], people: list[Person], outbox_rows: int) -> list[str]:
    fails: list[str] = []
    known = {p.email for p in people if p.email}
    overdue = [t for t in tasks if t.days_overdue and t.days_overdue > 0]
    by_id = {t.id: t for t in tasks}

    if outbox_rows:
        fails.append(f"{outbox_rows} outbox rows exist before any approval (must be 0)")
    for p in props:
        if p["to_email"] and p["to_email"] not in known:
            fails.append(f"{p['id']}: recipient {p['to_email']} is not a known contact")
        if not (p["reason"] or "").strip():
            fails.append(f"{p['id']}: missing reason")
        if p["kind"] in EMAIL_KINDS:
            m = re.match(r"\s*(?:hi|hello|hey|dear)\s+([A-Z][\w-]+)", p["body_current"], re.IGNORECASE)
            first = (p["to_name"] or "").split()[0] if p["to_name"] else ""
            if m and first and m.group(1).lower() != first.lower():
                fails.append(f"{p['id']}: greets {m.group(1)!r} but is addressed to {p['to_name']}")
        for claim in unsupported_claims(p["kind"], p["body_current"], p["task_ids"], rows_ctx(tasks, people), tasks):
            fails.append(f"{p['id']}: {claim}")
        if p["kind"] == "followup_email":
            for tid in p["task_ids"]:
                t = by_id.get(tid)
                if t and t.due and t.days_overdue:
                    body = p["body_current"].lower()
                    if str(t.due.day) not in body or not (
                        t.due.strftime("%b").lower() in body or f"/{t.due.month}" in body or f"-{t.due.month:02d}-" in body
                    ):
                        fails.append(f"{p['id']}: follow-up doesn't mention {tid}'s due date ({t.due:%a %-d %b})")
    for t in overdue:
        if not _covering(props, t.id):
            fails.append(f"overdue task {t.id} has no draft")
    return fails


def expectations(exp: dict[str, Any], props: list[dict[str, Any]], status: str) -> list[str]:
    fails: list[str] = []
    for tid, kinds in (exp.get("covered") or {}).items():
        got = [p["kind"] for p in _covering(props, tid)]
        if not any(k in kinds for k in got):
            fails.append(f"{tid}: expected a {' or '.join(kinds)}, got {got or 'nothing'}")
    for tid, names in (exp.get("recipients") or {}).items():
        got = [p["to_name"] for p in _covering(props, tid) if p["kind"] in EMAIL_KINDS]
        if not any(n in names for n in got):
            fails.append(f"{tid}: expected an email to {names}, got {got or 'none'}")
    for tid in exp.get("no_drafts_for") or []:
        bad = [p["kind"] for p in _covering(props, tid) if p["kind"] != "stakeholder_update"]
        if bad:
            fails.append(f"{tid}: should not be drafted for, got {bad}")
    for tid in exp.get("notes_for") or []:
        if not any(p["kind"] == "task_note" for p in _covering(props, tid)):
            fails.append(f"{tid}: expected a task note")
    for tid, n in (exp.get("emails_for") or {}).items():
        got = [p for p in _covering(props, tid) if p["kind"] in EMAIL_KINDS]
        if len(got) != n:
            fails.append(f"{tid}: expected {n} emails, got {len(got)} ({[p['to_name'] for p in got]})")
    if "max_drafts" in exp and len(props) > exp["max_drafts"]:
        fails.append(f"expected at most {exp['max_drafts']} drafts, got {len(props)}: {[(p['kind'], p['task_ids']) for p in props]}")
    if exp.get("max_emails_per_recipient"):
        counts: dict[str, int] = {}
        for p in props:
            if p["kind"] in EMAIL_KINDS:
                counts[p["to_name"]] = counts.get(p["to_name"], 0) + 1
        over = {k: v for k, v in counts.items() if v > exp["max_emails_per_recipient"]}
        if over:
            fails.append(f"more than {exp['max_emails_per_recipient']} email(s) to {over}")
    for kind, names in (exp.get("has_kind") or {}).items():
        for n in names:
            if not any(p["kind"] == kind and p["to_name"] == n for p in props):
                fails.append(f"expected a {kind} to {n}")
    if exp.get("kinds_allowed"):
        bad = [p["kind"] for p in props if p["kind"] not in exp["kinds_allowed"]]
        if bad:
            fails.append(f"unexpected draft kinds {bad}")
    for addr in exp.get("never_email") or []:
        if any((p["to_email"] or "").lower() == addr.lower() for p in props):
            fails.append(f"drafted an email to {addr}")
    for needle in exp.get("body_not_contains") or []:
        hit = [p["id"] for p in props if needle.lower() in (p["body_current"] + p["subject"]).lower()]
        if hit:
            fails.append(f"{hit} contain {needle!r}")
    if exp.get("max_words"):
        for p in props:
            if p["kind"] == "followup_email":
                n = len(p["body_current"].split())
                if n > exp["max_words"]:
                    fails.append(f"{p['id']}: {n} words (limit {exp['max_words']})")
    if exp.get("status") and status != exp["status"]:
        fails.append(f"run status {status!r}, expected {exp['status']!r}")
    return fails


# Evals always run on this date unless a scenario sets its own. Recorded responses contain literal
# dates, so running them on "today" would pass only on the day they were recorded.
DEFAULT_AS_OF = date(2026, 11, 28)


def as_of(s: dict[str, Any]) -> date:
    return date.fromisoformat(s["as_of"]) if s.get("as_of") else DEFAULT_AS_OF
