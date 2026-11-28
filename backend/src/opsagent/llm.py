"""Provider-agnostic chat model factory + cost accounting.

The provider is a config switch (`LLM_PROVIDER` / `LLM_MODEL`): Gemini free tier by
default, Ollama Cloud as an automatic fallback, and any Claude model for client work.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

from opsagent.config import PRICE_TABLE, Settings, get_settings


def _build(provider: str, model: str, s: Settings) -> BaseChatModel:
    # Imports are local so a deployment only loads the provider it uses.
    if provider == "google_genai":
        from langchain_google_genai import ChatGoogleGenerativeAI

        # Short timeout, one retry: when a model is overloaded, moving to the next model in
        # the fallback chain is faster than waiting on this one.
        return ChatGoogleGenerativeAI(
            model=model, google_api_key=s.google_api_key, max_retries=s.llm_max_retries, timeout=s.llm_timeout_s
        )
    if provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(
            model=model,
            base_url=s.ollama_base_url,
            client_kwargs={"headers": {"Authorization": f"Bearer {s.ollama_api_key}"}, "timeout": 60},
            temperature=0.2,
        )
    if provider == "anthropic":  # optional: `uv add langchain-anthropic` for client work
        from langchain_anthropic import ChatAnthropic  # type: ignore[import-not-found]

        kwargs: dict[str, Any] = {"model": model, "max_tokens": 4096, "timeout": 90}
        return ChatAnthropic(**kwargs)
    raise ValueError(f"unknown LLM provider: {provider}")


def chat_model(settings: Settings | None = None) -> BaseChatModel:
    s = settings or get_settings()
    return _build(s.llm_provider, s.llm_model, s)


def fallback_models(settings: Settings | None = None) -> list[tuple[str, BaseChatModel]]:
    s = settings or get_settings()
    out: list[tuple[str, BaseChatModel]] = []
    for entry in filter(None, (e.strip() for e in s.llm_fallbacks.split(","))):
        provider, _, model = entry.partition(":")
        if provider == "ollama" and not s.ollama_api_key:
            continue
        if provider == "google_genai" and not s.google_api_key:
            continue
        out.append((model, _build(provider, model, s)))
    return out


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    models: set[str] = field(default_factory=set)

    def add(self, msg: AIMessage, model_name: str) -> None:
        um = getattr(msg, "usage_metadata", None) or {}
        self.input_tokens += int(um.get("input_tokens", 0) or 0)
        self.output_tokens += int(um.get("output_tokens", 0) or 0)
        self.calls += 1
        self.models.add(model_name)

    def as_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "calls": self.calls,
        }


def paid_cost(input_tokens: int, output_tokens: int, model: str | None = None) -> float:
    """What this many tokens would cost at paid rates."""
    key = model or get_settings().llm_model
    pin, pout = PRICE_TABLE.get(key, PRICE_TABLE["default"])
    return round(input_tokens / 1e6 * pin + output_tokens / 1e6 * pout, 6)


def actual_cost(input_tokens: int, output_tokens: int, model: str | None = None) -> float:
    s = get_settings()
    return 0.0 if s.llm_free_tier else paid_cost(input_tokens, output_tokens, model)
