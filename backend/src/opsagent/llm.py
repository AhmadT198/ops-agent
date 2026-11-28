"""Provider-agnostic chat model factory + cost accounting.

The provider is a config switch (`LLM_PROVIDER` / `LLM_MODEL`): NVIDIA NIM's free tier by
default, Gemini's free tier as the automatic fallback, and any Claude model for client work.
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
    if provider == "nvidia":
        # NVIDIA NIM's hosted models speak the OpenAI chat API, tool calls included.
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=model, base_url=s.nvidia_base_url, api_key=s.nvidia_api_key,  # type: ignore[arg-type]
            timeout=s.llm_timeout_s, max_retries=s.llm_max_retries, temperature=0.2, max_tokens=2048,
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


def _has_key(provider: str, s: Settings) -> bool:
    return {"ollama": s.ollama_api_key, "google_genai": s.google_api_key, "nvidia": s.nvidia_api_key}.get(provider, "x") != ""


def _parse(spec: str, s: Settings) -> list[tuple[str, BaseChatModel]]:
    out: list[tuple[str, BaseChatModel]] = []
    for entry in filter(None, (e.strip() for e in spec.split(","))):
        provider, _, model = entry.partition(":")
        if _has_key(provider, s):
            out.append((model, _build(provider, model, s)))
    return out


def fallback_models(settings: Settings | None = None) -> list[tuple[str, BaseChatModel]]:
    s = settings or get_settings()
    return _parse(s.llm_fallbacks, s)


def model_chain(settings: Settings | None = None, spec: str = "") -> list[tuple[str, BaseChatModel]]:
    """Models to try in order, leaving out any whose provider has no API key configured.

    `spec` ("provider:model,...") overrides the default order (LLM_PROVIDER/LLM_MODEL, then
    LLM_FALLBACKS), e.g. the web demo's Gemini-first DEMO_LLM_CHAIN."""
    s = settings or get_settings()
    if spec:
        return _parse(spec, s)
    primary = [(s.llm_model, _build(s.llm_provider, s.llm_model, s))] if _has_key(s.llm_provider, s) else []
    return primary + fallback_models(s)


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
