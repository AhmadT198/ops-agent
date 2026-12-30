"""What the trace says a model read: a count of the history and the newest input, never the whole conversation."""
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from opsagent.graph.graph import _what_it_read

START = [SystemMessage("SECRET RULES"), HumanMessage("WHOLE TRACKER")]


def test_first_call_names_the_data_without_copying_it():
    read = _what_it_read(START)
    assert read["history"] == 0 and len(read["latest"]) == 1
    assert "SECRET" not in str(read) and "WHOLE" not in str(read)


def test_later_call_shows_only_the_newest_results():
    msgs = [*START, AIMessage("a"), ToolMessage("OLD", tool_call_id="1", name="summarize_project"), AIMessage("b"),
            ToolMessage("{}", tool_call_id="2", name="find_overdue_tasks", artifact="Found 3 overdue tasks"),
            ToolMessage("x" * 900, tool_call_id="3", name="create_task_note")]
    read = _what_it_read(msgs)
    assert read["history"] == 5
    assert read["latest"][0] == {"from": "find_overdue_tasks", "text": "Found 3 overdue tasks"}
    assert len(read["latest"]) == 2 and len(read["latest"][1]["text"]) <= 301


def test_a_reminder_from_the_app():
    read = _what_it_read([*START, AIMessage("Done."), HumanMessage("T-3 has no draft")])
    assert read == {"history": 3, "latest": [{"from": "app", "text": "T-3 has no draft"}]}
