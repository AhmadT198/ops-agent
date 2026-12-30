"""The ops-run graph.

    load_context -> agent <-> tools -> coverage_check -> (fan-out) approval x N -> summarize

`approval` calls `interrupt()` once per proposal, so the run pauses (checkpointed in
Postgres) until a human decides. Each proposal is resumed independently by its
interrupt id, from the web view or Slack.
"""

from __future__ import annotations

import hashlib
import json
import operator
import re
import time
from datetime import date
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Send, interrupt

from opsagent import db, llm, queue
from opsagent.config import get_settings
from opsagent.graph import prompts
from opsagent.models import Context, Task
from opsagent.outbox import service as outbox
from opsagent.tools import agent_tools as T
from opsagent.tools import date_reader
from opsagent.tools.normalize import check_columns, due_texts, infer_date_order, normalize_rows, overdue
from opsagent.trace.recorder import emit, tool_span
from opsagent.workspace import due_anchors, is_demo_sheet
from opsagent.workspace import get as get_workspace
from opsagent.workspace import load_context as load_ws_context

MAX_AGENT_STEPS = 14
MAX_NUDGES = 2
MAX_TONE_REWRITES = 2  # then the draft goes to the human with a warning, rather than not at all


class RunState(TypedDict, total=False):
    run_id: str
    workspace_id: str
    as_of: str
    ctx: dict[str, Any]
    tasks: list[dict[str, Any]]
    messages: Annotated[list[AnyMessage], add_messages]
    proposal_ids: Annotated[list[str], operator.add]
    steps: int
    nudges: int
    usage: dict[str, int]
    llm_mode: str  # live | record | replay
    cassette: str
    deadline: float  # epoch seconds; live model calls stop after it (0 = no limit)
    llm_chain: str  # model order for this run ("" = the default order)
    decisions: Annotated[list[dict[str, Any]], operator.add]


class ApprovalInput(TypedDict):
    run_id: str
    proposal_id: str


# ---- helpers ---------------------------------------------------------------------------


def _ctx(state: RunState) -> Context:
    return Context.model_validate(state["ctx"])


def _tasks(state: RunState) -> list[Task]:
    return [Task.model_validate(t) for t in state["tasks"]]


def proposal_id_for(run_id: str, tool_call_id: str) -> str:
    """Deterministic, so a replayed node can't create a duplicate proposal."""
    return "p_" + hashlib.sha256(f"{run_id}|{tool_call_id}".encode()).hexdigest()[:16]


def insert_proposal(run_id: str, workspace_id: str, pid: str, d: Any) -> bool:
    ws = get_workspace(workspace_id) or {}
    approvers = (ws.get("settings") or {}).get("approvers", {})
    assignee = approvers.get(d.kind)
    n = db.execute(
        """
        INSERT INTO proposals (id, run_id, workspace_id, kind, task_ids, to_name, to_email, subject,
                               body_original, body_current, reason, assignee)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING
        """,
        (pid, run_id, workspace_id, d.kind, d.task_ids, d.to_name, d.to_email, d.subject, d.body, d.body, d.reason, assignee),
    )
    return n > 0


_KIND_LABEL = {"stakeholder_update": "client update", "followup_email": "follow-up", "task_note": "task note"}


# ---- nodes -----------------------------------------------------------------------------


def load_context(state: RunState) -> RunState:
    run_id = state["run_id"]
    as_of = date.fromisoformat(state["as_of"])
    emit(run_id, "step", "load_context", "Reading tracker")
    t0 = time.perf_counter()
    ctx = load_ws_context(state["workspace_id"], as_of)
    check_columns(ctx.rows)
    anchors = due_anchors(state["workspace_id"], due_texts(ctx.rows, as_of), as_of)
    tasks = normalize_rows(ctx.rows, ctx.people, as_of, anchors=anchors)
    usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0}
    unclear = date_reader.unread(tasks)
    if unclear and get_settings().ai_date_reading:
        order = infer_date_order(ctx.rows)
        if state.get("llm_mode", "live") == "replay":
            picked = date_reader.recorded(unclear, as_of, order, state["cassette"])
        else:
            # The demo's dates move every day, so its answers are recorded: a busy free model can't leave them unread.
            use = state.get("llm_mode", "live") == "live" and is_demo_sheet(state["workspace_id"])
            known = date_reader.recorded(unclear, as_of, order, "demo") if use else {}
            picked, usage = date_reader.pick_dates([t for t in unclear if t not in known], as_of, order, state.get("deadline", 0))
            picked |= known
        tasks = normalize_rows(ctx.rows, ctx.people, as_of, anchors=anchors, picked=picked)
    emit(
        run_id, "tool_end", "read_tracker", f"Read {len(ctx.rows)} tracker rows",
        output={"rows": len(ctx.rows), "tasks": len(tasks), "dates": [
            {"id": t.id, "written": t.due_raw, "due": t.due.isoformat() if t.due else None,
             "by": "ai" if t.due_by_ai else "code" if t.due else None, "check": T.unread_due(t),
             "days_late": max(0, t.days_overdue or 0), "no_owner": t.owner_status == "missing", "done": t.status == "done"} for t in tasks
        ]}, duration_ms=int((time.perf_counter() - t0) * 1000),
    )
    emit(
        run_id, "tool_end", "read_email_threads",
        f"Read {len(ctx.threads)} email threads",
        output={"threads": [{"id": t.id, "subject": t.subject, "messages": len(t.messages)} for t in ctx.threads]},
    )
    if ctx.feedback:
        emit(run_id, "step", "feedback", f"Applying {len(ctx.feedback)} lesson(s) from earlier rejections", output=ctx.feedback)
    return {
        "ctx": ctx.model_dump(mode="json"),
        "tasks": [t.model_dump(mode="json") for t in tasks],
        "messages": [SystemMessage(prompts.system_prompt(ctx)), HumanMessage(prompts.data_message(ctx))],
        "steps": 0,
        "nudges": 0,
        "usage": usage,
    }


# Circuit breaker: a model that just failed goes to the back of the line for a while, so
# a run doesn't pay for the same outage on every step. Per process, which on serverless
# means per warm instance; that is enough to cover one run.
MODEL_COOLDOWN_S = 120.0
_model_down_until: dict[str, float] = {}


def _ordered(chain: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
    now = time.monotonic()
    healthy = [c for c in chain if _model_down_until.get(c[0], 0) <= now]
    cooling = [c for c in chain if _model_down_until.get(c[0], 0) > now]
    return healthy + cooling


class RunDeadline(RuntimeError):
    """The run's time budget ran out before the models answered."""


class UnusableReply(RuntimeError):
    """The model answered, but not with anything a run can act on."""


def _require_usable(msg: AIMessage, messages: list[AnyMessage]) -> None:
    """An empty or cut-off reply is a failed call. Read as an answer, it means "nothing more to
    draft", and every overdue task would quietly end up as a safety-net note."""
    if msg.tool_calls:
        return
    meta = msg.response_metadata or {}
    reason = str(meta.get("finish_reason") or meta.get("stop_reason") or "").lower()
    if reason in ("length", "max_tokens"):
        raise UnusableReply("ran out of output tokens before answering")
    if msg.invalid_tool_calls:
        raise UnusableReply("sent a tool call that can't be parsed")
    # After drafting, an empty message is just how some models stop.
    drafted = any(isinstance(m, ToolMessage) and "proposal_id" in str(m.content) for m in messages)
    if not str(msg.text or "").strip() and not drafted:
        raise UnusableReply("sent an empty reply")


def _invoke_with_fallbacks(
    messages: list[AnyMessage], run_id: str = "", deadline: float = 0, chain_spec: str = ""
) -> tuple[AIMessage, str]:
    s = get_settings()
    chain = _ordered(llm.model_chain(s, chain_spec))
    if not chain:
        raise RuntimeError("no LLM configured: set NVIDIA_API_KEY or GOOGLE_API_KEY")
    errors: list[str] = []
    for name, model in chain:
        if deadline and time.time() > deadline:
            raise RunDeadline("models too slow for this run's time budget: " + " | ".join(errors))
        try:
            msg = model.bind_tools(T.TOOLS).invoke(messages)
            _require_usable(msg, messages)
            _model_down_until.pop(name, None)
            return msg, name  # type: ignore[return-value]
        except Exception as e:  # overloaded / rate-limited / timeout: try the next model
            _model_down_until[name] = time.monotonic() + MODEL_COOLDOWN_S
            errors.append(f"{name}: {type(e).__name__}: {str(e)[:300]}")
            if run_id:
                emit(run_id, "error", name, f"{name} unavailable, trying the next model", output={"error": errors[-1]})
    raise RuntimeError("all models failed: " + " | ".join(errors))


def _replayed(state: RunState) -> tuple[AIMessage, str]:
    from opsagent import cassette

    msgs = cassette.load(state["cassette"], date.fromisoformat(state["as_of"]))
    i = state.get("steps", 0)
    msg = msgs[i] if i < len(msgs) else AIMessage("All overdue tasks are covered.")
    return msg, f"replay:{state['cassette']}"


def _next_message(state: RunState) -> tuple[AIMessage, str]:
    mode = state.get("llm_mode", "live")
    if mode == "replay":
        return _replayed(state)
    msg, model_name = _invoke_with_fallbacks(
        state["messages"], state["run_id"], state.get("deadline", 0), state.get("llm_chain", "")
    )
    if mode == "record":
        from opsagent import cassette

        cassette.record(state["run_id"], msg)
    return msg, model_name


def _what_it_read(messages: list[AnyMessage]) -> dict[str, Any]:
    """The model's input, for the trace: how many messages came earlier, and the newest ones in a line each."""
    start = next((i for i in range(len(messages), 0, -1) if isinstance(messages[i - 1], AIMessage)), 0)
    if start == 0:
        return {"history": 0, "latest": [{"from": "app", "text": "Its instructions, the project tracker and the recent client emails"}]}
    return {"history": start, "latest": [
        {"from": m.name or "tool", "text": _short(m.artifact or str(m.content))} if isinstance(m, ToolMessage)
        else {"from": "app", "text": _short(str(m.content))}
        for m in messages[start:]
    ]}


def agent(state: RunState) -> RunState:
    run_id = state["run_id"]
    t0 = time.perf_counter()
    try:
        msg, model_name = _next_message(state)
    except Exception as e:
        drafted = list(dict.fromkeys(state.get("proposal_ids") or []))
        # The demo has a recorded run to fall back on. Real work doesn't: there, no model at all still
        # means every overdue task reaches a person, as a note.
        if not drafted and (get_workspace(state["workspace_id"]) or {}).get("kind") != "real":
            raise
        # The models went away after drafting. Keep the work: the coverage check still makes
        # sure every overdue task has a draft (or a safety-net note), then humans decide.
        emit(run_id, "step", "agent",
             f"Models unavailable after {len(drafted)} draft(s); continuing with what was drafted",
             output={"error": str(e)[:300]})
        return {"messages": [AIMessage("Models unavailable; stopping here.")],
                "steps": state.get("steps", 0) + 1, "nudges": MAX_NUDGES + 1}
    ms = int((time.perf_counter() - t0) * 1000)
    um = getattr(msg, "usage_metadata", None) or {}
    usage = dict(state.get("usage") or {})
    usage["input_tokens"] = usage.get("input_tokens", 0) + int(um.get("input_tokens", 0) or 0)
    usage["output_tokens"] = usage.get("output_tokens", 0) + int(um.get("output_tokens", 0) or 0)
    usage["calls"] = usage.get("calls", 0) + 1
    db.execute(
        "UPDATE runs SET input_tokens=%s, output_tokens=%s, llm_calls=%s, model=%s WHERE id=%s",
        (usage["input_tokens"], usage["output_tokens"], usage["calls"], model_name, run_id),
    )
    calls = [tc["name"] for tc in (msg.tool_calls or [])]
    text = msg.text if isinstance(msg.text, str) else str(msg.content)
    emit(
        run_id, "llm", model_name, "",
        input=_what_it_read(state["messages"]),
        output={"tool_calls": calls, "text": text[:600], "tokens": um}, duration_ms=ms,
    )
    return {"messages": [msg], "steps": state.get("steps", 0) + 1, "usage": usage}


def route_after_agent(state: RunState) -> str:
    last = state["messages"][-1]
    if isinstance(last, AIMessage) and last.tool_calls and state.get("steps", 0) < MAX_AGENT_STEPS:
        return "tools"
    return "coverage_check"


def tools(state: RunState) -> RunState:
    run_id, ws_id = state["run_id"], state["workspace_id"]
    ctx, tasks = _ctx(state), _tasks(state)
    last = state["messages"][-1]
    assert isinstance(last, AIMessage)
    out_msgs: list[ToolMessage] = []
    new_ids: list[str] = []
    # (kind, task, recipient) already drafted in this run, so the draft tools can refuse repeats
    prior = state.get("proposal_ids") or []
    drafted: set[tuple[str, str, str]] = {
        (r["kind"], t, r["to_name"])
        for r in (db.fetchall("SELECT kind, task_ids, to_name FROM proposals WHERE id = ANY(%s)", (prior,)) if prior else [])
        for t in r["task_ids"]
    }
    rewrites = sum(isinstance(m, ToolMessage) and m.status == "error" and "Rewrite this update" in str(m.content)
                   for m in state["messages"])
    for tc in last.tool_calls:
        name, args, tcid = tc["name"], tc.get("args") or {}, tc["id"] or ""
        try:
            if name == "summarize_project":
                with tool_span(run_id, name, "Summarising project", args) as span:
                    result = T.run_summarize_project(ctx, tasks)
                    span["output"] = result
                    span["label"] = f"{result['total_tasks']} tasks, {len(result['overdue_ids'])} overdue"
            elif name == "find_overdue_tasks":
                with tool_span(run_id, name, "Looking for overdue tasks", args) as span:
                    result = T.run_find_overdue_tasks(ctx, tasks)
                    span["output"] = result
                    n = result["count"]
                    span["label"] = f"Found {n} overdue task{'s' if n != 1 else ''}"
            elif name in T.DRAFT_TOOLS:
                kind = T.KIND_BY_TOOL[name]
                who = args.get("to_name") or "ops lead"
                with tool_span(run_id, name, f"Drafting {_KIND_LABEL[kind]} for {who}…", args) as span:
                    try:
                        draft = T.validate_draft(name, args, ctx, tasks, frozenset(drafted),
                                                 allow_claims=rewrites >= MAX_TONE_REWRITES)
                    except T.ToolError:
                        raise
                    except Exception as e:  # arguments of the wrong type: the model's mistake, not a crash
                        raise T.ToolError(f"Invalid arguments ({e}). Follow the tool's schema exactly.") from None
                    pid = proposal_id_for(run_id, tcid)
                    insert_proposal(run_id, ws_id, pid, draft)
                    new_ids.append(pid)
                    drafted.update((draft.kind, t, draft.to_name) for t in draft.task_ids)
                    result = {"ok": True, "proposal_id": pid, "status": "pending human approval"}
                    span["output"] = {**result, "to": draft.to_email, "task_ids": draft.task_ids}
                    span["label"] = f"Drafted {_KIND_LABEL[kind]} for {draft.to_name or 'ops lead'}"
            else:
                raise T.ToolError(f"Unknown tool {name}")
            # the artifact is for the trace; the model is not sent it
            out_msgs.append(ToolMessage(json.dumps(result, default=str), tool_call_id=tcid, name=name, artifact=span["label"]))
        except T.ToolError as e:
            told = f"{e.why}. The agent is rewriting it" if isinstance(e, T.ToneError) else re.sub(r"[\[\]']", "", str(e))
            emit(run_id, "error", name, f"Rejected draft: {told}", output={"error": str(e)})
            out_msgs.append(ToolMessage(json.dumps({"ok": False, "error": str(e)}), tool_call_id=tcid, name=name, status="error",
                                        artifact=f"Rejected draft: {told}"))
    return {"messages": out_msgs, "proposal_ids": new_ids}


def _covered(state: RunState) -> set[str]:
    ids = state.get("proposal_ids") or []
    if not ids:
        return set()
    rows = db.fetchall("SELECT task_ids FROM proposals WHERE id = ANY(%s)", (ids,))
    return {t for r in rows for t in r["task_ids"]}


def _owners_not_asked(state: RunState) -> dict[str, str]:
    """task ID -> owner, for overdue tasks the client hears about while the owner doesn't. A note counts:
    then a person already decides what happens."""
    ids = state.get("proposal_ids") or []
    rows = db.fetchall("SELECT kind, task_ids FROM proposals WHERE id = ANY(%s)", (ids,)) if ids else []
    asked = {t for r in rows if r["kind"] != "stakeholder_update" for t in r["task_ids"]}
    told = {t for r in rows if r["kind"] == "stakeholder_update" for t in r["task_ids"]} - asked
    return {t.id: who for t in overdue(_tasks(state)) if t.id in told and (who := T.owner_to_chase(t))}


def _clients_without_update(state: RunState) -> list[str]:
    asked = {q["client"] for q in T.client_questions(_ctx(state))}
    if not asked:
        return []
    ids = state.get("proposal_ids") or []
    rows = db.fetchall("SELECT to_name FROM proposals WHERE id = ANY(%s) AND kind='stakeholder_update'", (ids,)) if ids else []
    return sorted(asked - {r["to_name"] for r in rows})


def _days_ago(n: int) -> str:
    return "today" if n <= 0 else "yesterday" if n == 1 else f"{n} days ago"


def _short(text: str, limit: int = 300) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def coverage_check(state: RunState) -> RunState:
    run_id = state["run_id"]
    due = [t for t in overdue(_tasks(state))]
    missing = [t.id for t in due if t.id not in _covered(state)]
    waiting = _clients_without_update(state)
    if waiting and state.get("nudges", 0) < MAX_NUDGES and state.get("steps", 0) < MAX_AGENT_STEPS:
        emit(run_id, "step", "coverage_check", f"{', '.join(waiting)} asked a question and has no reply yet. Asking the agent")
        return {"messages": [HumanMessage(prompts.NUDGE_CLIENT.format(missing=", ".join(waiting)))],
                "nudges": state.get("nudges", 0) + 1}
    unasked = _owners_not_asked(state)
    if not missing and not unasked and not waiting:
        emit(run_id, "step", "coverage_check", f"Every overdue task has a draft ({len(due)}/{len(due)})")
        return _note_unread_dates(state)
    if state.get("nudges", 0) < MAX_NUDGES and state.get("steps", 0) < MAX_AGENT_STEPS:
        ask = []
        if missing:
            emit(run_id, "step", "coverage_check", f"Not covered yet: {', '.join(missing)}. Asking the agent to finish")
            ask.append(prompts.NUDGE.format(missing=", ".join(missing)))
        if unasked:
            emit(run_id, "step", "coverage_check",
                 f"{', '.join(sorted(set(unasked.values())))} hasn't been asked about {', '.join(unasked)}. Asking the agent")
            ask.append(prompts.NUDGE_OWNER.format(missing=", ".join(f"{t} ({who})" for t, who in unasked.items())))
        return {"messages": [HumanMessage("\n".join(ask))], "nudges": state.get("nudges", 0) + 1}
    # Last resort, deterministic: a note, so nothing overdue and no client's question is silently dropped.
    from opsagent.models import ProposalDraft

    new_ids = []
    for tid in [*missing, *unasked]:
        t = next(x for x in due if x.id == tid)
        why = (f"It is in the client update, but {unasked[tid]} hasn't been asked about it, so please follow up with them."
               if tid in unasked else "The agent could not draft a message for it, so please check the owner "
               f"({t.owner_raw or 'missing'}) and decide the next step.")
        d = ProposalDraft(
            kind="task_note", task_ids=[tid], subject=T.note_subject([t]),
            body=f"{t.title} ({tid}) is {t.days_overdue} days overdue (due {t.due}). {why}",
            reason="Safety net: every overdue task must be surfaced to a human.",
        )
        pid = proposal_id_for(run_id, f"coverage:{tid}")
        insert_proposal(run_id, state["workspace_id"], pid, d)
        new_ids.append(pid)
    asked = T.client_questions(_ctx(state))
    for who in waiting:
        # quoted as data, for the ops lead to read: the words are the client's, not ours
        lines = [f'- "{_short(q["question"])}" ({q["subject"]}, {_days_ago(q["days_ago"])})' for q in asked if q["client"] == who]
        d = ProposalDraft(
            kind="task_note", task_ids=[], subject=T.one_line(f"Note: {who} is waiting for a reply"),
            body=f"{who} asked a question and the agent could not draft an answer, so please reply to them:\n\n" + "\n".join(lines)[:3000],
            reason="Safety net: every client question must be surfaced to a human.",
        )
        pid = proposal_id_for(run_id, f"coverage:client:{who}")
        insert_proposal(run_id, state["workspace_id"], pid, d)
        new_ids.append(pid)
    emit(run_id, "step", "coverage_check", f"Added {len(new_ids)} safety-net note(s)",
         output={"tasks": [*missing, *unasked], "clients": waiting})
    new_ids += _note_unread_dates(state).get("proposal_ids", [])
    return {"proposal_ids": new_ids, "nudges": MAX_NUDGES + 1}


def _note_unread_dates(state: RunState) -> RunState:
    """A task whose date nobody can read may be late already, and no overdue check will ever find it.
    The agent is told and usually writes a note. If it didn't, one note lists them all."""
    from opsagent.models import ProposalDraft

    # Only a note counts: an email that mentions the task doesn't tell anyone its date is unclear.
    ids = state.get("proposal_ids") or []
    notes = db.fetchall("SELECT task_ids FROM proposals WHERE id = ANY(%s) AND kind='task_note'", (ids,)) if ids else []
    told = {i for n in notes for i in n["task_ids"]}
    left = [t for t in _tasks(state) if T.unread_due(t) and t.id not in told]
    if not left:
        return {}
    listed = "\n".join(f"- {_short(t.title, 80)} ({t.id}): “{_short(t.due_raw, 60)}”" for t in left[:40])
    more = f"\n…and {len(left) - 40} more" if len(left) > 40 else ""
    d = ProposalDraft(
        kind="task_note", task_ids=[t.id for t in left], subject="Note: due dates to check",
        body=f"These due dates can't be read, so nobody knows if the tasks are late. Please write each as one date:\n\n{listed}{more}",
        reason="Safety net: a date that can't be read is never guessed, so a person has to look.",
    )
    pid = proposal_id_for(state["run_id"], "coverage:dates")
    insert_proposal(state["run_id"], state["workspace_id"], pid, d)
    emit(state["run_id"], "step", "coverage_check", f"{len(left)} due date{'s' if len(left) != 1 else ''} can't be read. Added a note",
         output={"tasks": [t.id for t in left]})
    return {"proposal_ids": [pid]}


def route_after_coverage(state: RunState) -> Any:
    last = state["messages"][-1]
    if isinstance(last, HumanMessage) and state.get("nudges", 0) <= MAX_NUDGES and last.content.startswith(("These overdue", "These clients")):
        return "agent"
    ids = list(dict.fromkeys(state.get("proposal_ids") or []))
    if not ids:
        return "summarize"
    db.execute("UPDATE runs SET status='awaiting_approval' WHERE id=%s AND status='running'", (state["run_id"],))
    n = len(ids)
    emit(state["run_id"], "interrupt", "approvals", f"{n} draft{'s' if n != 1 else ''} ready for review")
    return [Send("approval", {"run_id": state["run_id"], "proposal_id": pid}) for pid in ids]


def approval(inp: ApprovalInput) -> RunState:
    """Pause until a human decides. Nothing below `interrupt()` runs without a decision."""
    interrupt({"proposal_id": inp["proposal_id"]})
    run_id, pid = inp["run_id"], inp["proposal_id"]
    p = db.fetchone("SELECT * FROM proposals WHERE id=%s", (pid,))
    # The decision row is the truth, not the resume payload: it holds the exact version and text
    # the person saw, whoever or whatever resumed the run.
    d = db.fetchone("SELECT * FROM decisions WHERE proposal_id=%s", (pid,))
    if p is None or d is None:
        raise RuntimeError(f"{pid} was resumed without a recorded decision")
    actor = d["actor"]
    if d["decision"] == "approve":
        ws = get_workspace(p["workspace_id"]) or {}
        key = outbox.enqueue(p, ws, actor, d["version"], d["body"])
        db.execute("UPDATE proposals SET status='approved', decided_at=COALESCE(decided_at, now()) WHERE id=%s AND status='pending'", (pid,))
        emit(run_id, "decision", "approve", f"{actor} approved the {_KIND_LABEL[p['kind']]} to {p['to_name'] or 'ops lead'}",
             output={"proposal_id": pid, "version": d["version"], "key": key}, actor=actor)
        try:
            queue.publish_send(key)
        except Exception as e:  # row stays queued; the sweeper or "Retry send" delivers it
            emit(run_id, "error", "queue", f"Queue unavailable, send will be retried: {e}", output={"key": key})
    else:
        reason = (d["reason"] or "").strip()
        db.execute("UPDATE proposals SET status='rejected', decided_at=COALESCE(decided_at, now()) WHERE id=%s", (pid,))
        if reason:
            exists = db.fetchone("SELECT 1 FROM feedback WHERE workspace_id=%s AND reason=%s AND proposal_kind=%s",
                                 (p["workspace_id"], reason, p["kind"]))
            if not exists:
                db.execute("INSERT INTO feedback (workspace_id, proposal_kind, reason) VALUES (%s,%s,%s)",
                           (p["workspace_id"], p["kind"], reason))
        emit(run_id, "decision", "reject",
             f"{actor} rejected the {_KIND_LABEL[p['kind']]}" + (f": “{reason}”" if reason else ""),
             output={"proposal_id": pid, "reason": reason}, actor=actor)
    db.execute("UPDATE decisions SET applied_at=now() WHERE proposal_id=%s", (pid,))
    return {"decisions": [{"proposal_id": pid, "decision": d["decision"], "actor": actor}]}


def summarize(state: RunState) -> RunState:
    from opsagent.runs import finalize

    finalize(state["run_id"])
    return {}


def build(checkpointer: Any):  # type: ignore[no-untyped-def]
    g = StateGraph(RunState)
    g.add_node("load_context", load_context)
    g.add_node("agent", agent)
    g.add_node("tools", tools)
    g.add_node("coverage_check", coverage_check)
    g.add_node("approval", approval)
    g.add_node("summarize", summarize)
    g.add_edge(START, "load_context")
    g.add_edge("load_context", "agent")
    g.add_conditional_edges("agent", route_after_agent, ["tools", "coverage_check"])
    g.add_edge("tools", "agent")
    g.add_conditional_edges("coverage_check", route_after_coverage, ["agent", "approval", "summarize"])
    g.add_edge("approval", "summarize")
    g.add_edge("summarize", END)
    return g.compile(checkpointer=checkpointer)
