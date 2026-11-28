"""A model that just failed is tried last for a while, so one outage isn't paid on every step."""

from opsagent.graph import graph


class Boom:
    calls = 0

    def bind_tools(self, _tools):
        return self

    def invoke(self, _messages):
        Boom.calls += 1
        raise RuntimeError("503 overloaded")


class Ok:
    def bind_tools(self, _tools):
        return self

    def invoke(self, _messages):
        from langchain_core.messages import AIMessage

        return AIMessage("ok")


def test_failed_primary_is_skipped_on_the_next_call(monkeypatch):
    graph._model_down_until.clear()
    Boom.calls = 0
    monkeypatch.setattr(graph.llm, "model_chain", lambda s, spec="": [(s.llm_model, Boom()), ("backup", Ok())])
    _, name1 = graph._invoke_with_fallbacks([])
    _, name2 = graph._invoke_with_fallbacks([])
    assert (name1, name2) == ("backup", "backup")
    assert Boom.calls == 1  # second call went straight to the backup


def test_cooling_models_are_still_tried_when_nothing_else_works(monkeypatch):
    graph._model_down_until.clear()
    monkeypatch.setattr(graph.llm, "model_chain", lambda s, spec="": [(s.llm_model, Ok())])
    s = graph.get_settings()
    graph._model_down_until[s.llm_model] = 1e18
    _, name = graph._invoke_with_fallbacks([])
    assert name == s.llm_model
    assert s.llm_model not in graph._model_down_until  # recovered


def test_past_deadline_stops_trying_models(monkeypatch):
    import time

    import pytest

    graph._model_down_until.clear()
    Boom.calls = 0
    monkeypatch.setattr(graph.llm, "model_chain", lambda s, spec="": [(s.llm_model, Boom()), ("backup", Ok())])
    with pytest.raises(graph.RunDeadline):
        graph._invoke_with_fallbacks([], deadline=time.time() - 1)
    assert Boom.calls == 0


def test_provider_without_key_is_left_out(monkeypatch):
    from opsagent import llm
    from opsagent.config import Settings

    s = Settings(nvidia_api_key="", google_api_key="g", llm_provider="nvidia",
                 llm_model="nvidia/x", llm_fallbacks="nvidia:nvidia/y,google_genai:gemini-z")
    assert [n for n, _ in llm.model_chain(s)] == ["gemini-z"]


def test_demo_chain_puts_gemini_first_default_puts_nim_first():
    from opsagent import llm
    from opsagent.config import Settings

    s = Settings(nvidia_api_key="n", google_api_key="g")
    assert llm.model_chain(s)[0][0].startswith("nvidia/")
    assert llm.model_chain(s, s.demo_llm_chain)[0][0].startswith("gemini-")
