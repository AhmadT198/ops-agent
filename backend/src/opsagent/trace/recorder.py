"""Trace events: the public, human-readable record of a run.

Every step, tool call, LLM call, approval and send lands in `trace_events`, and is also
pushed to the live progress stream when the graph is being streamed.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from psycopg.errors import UniqueViolation

from opsagent import db


def _stream_write(event: dict[str, Any]) -> None:
    try:
        from langgraph.config import get_stream_writer

        get_stream_writer()(event)
    except Exception:  # not inside a streamed graph run
        pass


def emit(
    run_id: str,
    kind: str,
    name: str,
    label: str = "",
    input: Any = None,
    output: Any = None,
    actor: str | None = None,
    duration_ms: int | None = None,
) -> dict[str, Any]:
    for _ in range(5):  # parallel approval branches can race for the next seq
        try:
            row = db.fetchone(
                """
                INSERT INTO trace_events (run_id, seq, kind, name, label, input, output, actor, duration_ms)
                SELECT %s, COALESCE(MAX(seq), 0) + 1, %s, %s, %s, %s, %s, %s, %s
                FROM trace_events WHERE run_id = %s
                RETURNING id, seq, kind, name, label, actor, duration_ms, created_at
                """,
                (
                    run_id,
                    kind,
                    name,
                    label,
                    db.jsonb(input) if input is not None else None,
                    db.jsonb(output) if output is not None else None,
                    actor,
                    duration_ms,
                    run_id,
                ),
            )
            break
        except UniqueViolation:
            continue
    else:  # pragma: no cover
        raise RuntimeError("could not allocate trace seq")
    event = {"type": "trace", **{k: (str(v) if k == "created_at" else v) for k, v in row.items()}}
    if label:
        # the one result the page needs while the run is still going: it marks the overdue rows
        _stream_write({**event, "output": output} if (kind, name) == ("tool_end", "find_overdue_tasks") else event)
    return event


@contextmanager
def tool_span(run_id: str, name: str, label: str, input: Any) -> Iterator[dict[str, Any]]:
    """Record tool_start / tool_end around a tool execution. Put the result in span['output']."""
    emit(run_id, "tool_start", name, label, input=input)
    span: dict[str, Any] = {"output": None}
    t0 = time.perf_counter()
    try:
        yield span
    except Exception as e:
        if "ToolError" not in {c.__name__ for c in type(e).__mro__}:  # validation errors are recorded by the caller
            emit(run_id, "error", name, f"{name} failed: {e}", output={"error": str(e)})
        raise
    finally:
        ms = int((time.perf_counter() - t0) * 1000)
    emit(run_id, "tool_end", name, span.get("label", ""), output=span["output"], duration_ms=ms)


def events(run_id: str) -> list[dict[str, Any]]:
    return db.fetchall(
        "SELECT seq, kind, name, label, input, output, actor, duration_ms, created_at "
        "FROM trace_events WHERE run_id = %s ORDER BY seq",
        (run_id,),
    )
