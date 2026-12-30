"""What the trace says a model read: a count of the chat history, and the newest prompt in full."""
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from opsagent.graph.graph import _what_it_read

START = [SystemMessage("RULES"), HumanMessage("TRACKER")]


def test_first_call():
    assert _what_it_read(START) == {"history": 1, "prompt": [{"from": "app", "text": "TRACKER"}]}


def test_later_call_has_the_newest_results_in_full_and_only_counts_the_rest():
    long = "x" * 3000
    msgs = [*START, AIMessage("a"), ToolMessage("OLD", tool_call_id="1", name="summarize_project"), AIMessage("b"),
            ToolMessage(long, tool_call_id="2", name="find_overdue_tasks"),
            ToolMessage("no", tool_call_id="3", name="create_task_note", status="error")]
    assert _what_it_read(msgs) == {"history": 5, "prompt": [
        {"from": "find_overdue_tasks", "text": long}, {"from": "create_task_note", "text": "no"}]}


def test_a_reminder_from_the_app():
    read = _what_it_read([*START, AIMessage("Done."), HumanMessage("T-3 has no draft")])
    assert read == {"history": 3, "prompt": [{"from": "app", "text": "T-3 has no draft"}]}
