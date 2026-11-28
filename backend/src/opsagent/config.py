"""Runtime configuration, read from environment variables (and `.env` locally)."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

# USD per 1M tokens (input, output) at *paid* rates. Free-tier runs cost $0, but the
# summary card also shows what the same run would cost on a paid plan.
# Re-check against provider pricing pages before launch.
# Keyed by model name. Source: aistudio.google.com/docs/pricing (checked 2026-11-28).
PRICE_TABLE: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.8-flash": (0.75, 3.75),  # rises to $1.50 / $7.50 on 2027-01-01
    "gemini-3.1-flash-lite": (0.30, 2.50),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "default": (0.30, 2.50),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    env: str = "dev"  # dev | test | prod
    public_base_url: str = "http://localhost:8000"  # where QStash can reach the worker
    web_origin: str = "http://localhost:3000"

    # LLM
    llm_provider: str = "google_genai"  # google_genai | ollama | anthropic
    llm_model: str = "gemini-3.5-flash-lite"
    # Tried in order when the primary is overloaded (503) or rate-limited (429).
    # Format: "provider:model,provider:model". Ollama entries are skipped without a key.
    llm_fallbacks: str = "google_genai:gemini-3.1-flash-lite,google_genai:gemini-3.8-flash,ollama:gpt-oss:120b"
    llm_free_tier: bool = True
    llm_timeout_s: float = 40  # per model call; prod sets 20 so a stuck model hands over sooner
    llm_max_retries: int = 1
    google_api_key: str = ""
    ollama_api_key: str = ""
    ollama_base_url: str = "https://ollama.com"

    # Storage
    database_url: str = "postgresql://ops:ops@localhost:5442/ops"
    database_url_direct: str = ""
    # Own schema, so the app can share a Supabase project with others without touching
    # their tables. Every connection sets search_path to this schema only.
    db_schema: str = ""
    db_pool_max: int = 5
    upstash_redis_rest_url: str = "http://localhost:8079"
    upstash_redis_rest_token: str = "local-dev-token"

    # Queue
    qstash_url: str = "http://127.0.0.1:8080"
    qstash_token: str = ""
    qstash_current_signing_key: str = ""
    qstash_next_signing_key: str = ""
    queue_mode: str = "qstash"  # qstash | inline (tests) | manual (tests drive the worker)
    qstash_max_retries: int = 3  # free plan limit; the outbox lock + backoff is sized for it

    # Slack
    slack_bot_token: str = ""
    slack_signing_secret: str = ""
    slack_demo_channel: str = ""

    # Google
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_sheets_api_key: str = ""
    demo_sheet_id: str = ""
    ops_lead_emails: str = ""

    # Security
    session_secret: str = "dev-session-secret-change-me"
    fernet_key: str = ""
    turnstile_secret_key: str = ""
    cron_secret: str = ""
    demo_runs_per_ip_per_hour: int = 5
    daily_llm_request_budget: int = 400

    # Observability
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    # Fault injection (local demo + tests only)
    fault_crash_after_provider_send: bool = False

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    @property
    def ops_leads(self) -> set[str]:
        return {e.strip().lower() for e in self.ops_lead_emails.split(",") if e.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
