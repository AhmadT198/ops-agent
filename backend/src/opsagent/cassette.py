"""Record / replay LLM responses.

- Evals run live on main and in replay mode on PRs (no secrets needed).
- The public demo falls back to a recorded run when the daily LLM budget is spent.
A cassette is the ordered list of model responses for one scenario.
"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, messages_from_dict, messages_to_dict

from opsagent import kv

CASSETTE_DIR = Path(__file__).parent / "fixtures" / "cassettes"


def load(name: str) -> list[AIMessage]:
    path = CASSETTE_DIR / f"{name}.json"
    if not path.exists():
        res = resources.files("opsagent.fixtures").joinpath(f"cassettes/{name}.json")
        data = json.loads(res.read_text())
    else:
        data = json.loads(path.read_text())
    return messages_from_dict(data["messages"])  # type: ignore[return-value]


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
