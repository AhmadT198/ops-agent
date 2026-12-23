"""Record / replay LLM responses.

- Evals run live on main and in replay mode on PRs (no secrets needed).
- The public demo falls back to a recorded run when the daily LLM budget is spent.
A cassette is the ordered list of model responses for one scenario.

Dates: the demo tracker moves with the calendar, so a recording that says "Mon 23 Nov" is wrong
the next day. `demo.json` therefore stores dates as `{{offset|format}}` (days from the run's
date, strftime format) and `load` fills them in. Eval cassettes keep literal dates instead,
because evals always run on a fixed date (see evals.checks.as_of).
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, messages_from_dict, messages_to_dict

from opsagent import kv

CASSETTE_DIR = Path(__file__).parent / "fixtures" / "cassettes"


_DATE = re.compile(r"\{\{(-?\d+)\|([^}]+)\}\}")


def render_dates(text: str, as_of: date) -> str:
    return _DATE.sub(lambda m: (as_of + timedelta(days=int(m.group(1)))).strftime(m.group(2)), text)


def load(name: str, as_of: date) -> list[AIMessage]:
    return messages_from_dict(_read(name, as_of)["messages"])  # type: ignore[return-value]


def meta(name: str, as_of: date) -> dict[str, Any]:
    return _read(name, as_of).get("meta") or {}


def _read(name: str, as_of: date) -> dict[str, Any]:
    path = CASSETTE_DIR / f"{name}.json"
    if not path.exists():
        res = resources.files("opsagent.fixtures").joinpath(f"cassettes/{name}.json")
        text = res.read_text()
    else:
        text = path.read_text()
    data: dict[str, Any] = json.loads(render_dates(text, as_of))
    return data


def save(name: str, messages: list[AIMessage], meta: dict[str, Any] | None = None) -> Path:
    CASSETTE_DIR.mkdir(parents=True, exist_ok=True)
    path = CASSETTE_DIR / f"{name}.json"
    path.write_text(json.dumps({"meta": meta or {}, "messages": messages_to_dict(messages)}, indent=1, default=str))
    return path


def exists(name: str) -> bool:
    return (CASSETTE_DIR / f"{name}.json").exists()


# Recording happens per run; the list lives in Redis so it survives across serverless steps.
def record(run_id: str, msg: AIMessage) -> None:
    kv.redis().rpush(kv.k("cassette", run_id), json.dumps(messages_to_dict([msg])[0], default=str))
    kv.redis().expire(kv.k("cassette", run_id), 86_400)


def recorded(run_id: str) -> list[AIMessage]:
    raw = kv.redis().lrange(kv.k("cassette", run_id), 0, -1)
    return messages_from_dict([json.loads(r) for r in raw])  # type: ignore[return-value]
