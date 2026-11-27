"""Fixture-backed tracker + inbox, used by the public demo, evals and tests."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from importlib import resources
from typing import Any

import yaml

from opsagent.models import EmailMessage, EmailThread, Person, TrackerRow


@lru_cache
def load_raw(name: str = "demo") -> dict[str, Any]:
    text = resources.files("opsagent.fixtures").joinpath(f"{name}.yaml").read_text()
    return yaml.safe_load(text)


def render_rows(spec: dict[str, Any], as_of: date) -> list[TrackerRow]:
    """Turn fixture rows (with day offsets) into the messy strings a human would type."""
    columns: list[str] = spec["columns"]
    rows: list[TrackerRow] = []
    for i, r in enumerate(spec["rows"], start=2):  # row 1 is the header in a sheet
        cells = {c: str(r.get(c, "") or "") for c in columns}
        if "due_text" in r:  # literal messy text like "next fri" or "EOW"
            cells["Due"] = str(r["due_text"])
        elif r.get("due") is None:
            cells["Due"] = ""
        else:
            d = as_of + timedelta(days=int(r["due"]))
            cells["Due"] = d.strftime(r.get("fmt") or "%Y-%m-%d")
        cells["ID"] = r["id"]
        rows.append(TrackerRow(row=i, cells=cells))
    return rows


def render_threads(spec: dict[str, Any], as_of: date) -> list[EmailThread]:
    base = datetime.combine(as_of, time(9, 30), tzinfo=timezone.utc)
    threads = []
    for t in spec.get("threads", []):
        msgs = [
            EmailMessage(
                sender=m["sender"],
                sender_email=m["sender_email"],
                to=m.get("to", []),
                sent_at=base - timedelta(days=m.get("ago_days", 0)),
                body=m["body"],
            )
            for m in t["messages"]
        ]
        threads.append(EmailThread(id=t["id"], subject=t["subject"], messages=msgs))
    return threads


def people(spec: dict[str, Any]) -> list[Person]:
    return [Person(**p) for p in spec.get("people", [])]
