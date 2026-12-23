"""Domain models shared by connectors, tools, the graph and the API."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

ProposalKind = Literal["stakeholder_update", "followup_email", "task_note"]


class Person(BaseModel):
    name: str
    email: str | None = None
    role: str = "team"  # team | client | freelancer | ops_lead
    slack_user_id: str | None = None


class TrackerRow(BaseModel):
    """A raw row exactly as it appears in the sheet: everything is a messy string."""

    row: int
    cells: dict[str, str]


class Task(BaseModel):
    """A tracker row after deterministic normalisation."""

    id: str
    title: str
    owner_raw: str = ""
    owner: str | None = None  # resolved person name
    owner_email: str | None = None
    owner_role: str | None = None
    owner_status: Literal["resolved", "ambiguous", "missing", "unknown"] = "missing"
    owner_candidates: list[str] = Field(default_factory=list)
    due_raw: str = ""
    due: date | None = None
    due_first_seen: date | None = None  # for relative dates ("EOW"): the day they are counted from
    due_by_ai: bool = False  # a model picked it among the dates in `due_raw`; code couldn't settle on one
    status_raw: str = ""
    status: Literal["todo", "in_progress", "waiting", "blocked", "done", "unknown"] = "unknown"
    waiting_on_client: bool = False
    client: str = ""
    notes: str = ""
    days_overdue: int | None = None
    row: int = 0


class EmailMessage(BaseModel):
    sender: str
    sender_email: str
    to: list[str] = Field(default_factory=list)
    sent_at: datetime
    body: str


class EmailThread(BaseModel):
    id: str
    subject: str
    messages: list[EmailMessage]


class ProposalDraft(BaseModel):
    kind: ProposalKind
    task_ids: list[str]
    to_name: str = ""
    to_email: str | None = None
    subject: str = ""
    body: str
    reason: str
    assignee: str | None = None


class Context(BaseModel):
    workspace_id: str
    as_of: date
    rows: list[TrackerRow]
    threads: list[EmailThread]
    people: list[Person]
    feedback: list[str] = Field(default_factory=list)
    agency_name: str = "Northwind Studio"
    sender_name: str = "Jordan Lee"
    timezone: str = "UTC"  # which day a message was sent on
