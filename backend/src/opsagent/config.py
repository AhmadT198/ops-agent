"""Runtime configuration, read from environment variables (and `.env` locally)."""

from __future__ import annotations

import os
import secrets
from functools import lru_cache
from pathlib import Path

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
    # NVIDIA NIM's hosted free tier has no per-token price; its runs are estimated at the
    # default (Flash-Lite) rate below so the "at paid rates" figure stays comparable.
    "default": (0.30, 2.50),
}


# Values that are public knowledge. They work on a laptop and are refused in production.
DEFAULT_SESSION_SECRET = "dev-session-secret-change-me"
QSTASH_DEV_KEYS = {"sig_7kYjw48mhY7kAjqNGcy6cr29RJ6r", "sig_5ZB6DVzB1wjE8S6rZ7eenA8Pdnhs"}


class UnsafeConfig(RuntimeError):
    pass


class Settings(BaseSettings):
    # Tests switch .env off: it may hold the real database and API keys.
    model_config = SettingsConfigDict(
        env_file=None if os.environ.get("OPSAGENT_NO_DOTENV") else (".env", "../.env"), extra="ignore"
    )

    env: str = "dev"  # dev | test | prod
    public_base_url: str = "http://localhost:8000"  # where QStash can reach the worker
    web_origin: str = "http://localhost:3000"

    # LLM
    # Default order, for runs nobody is watching live (Slack, the daily schedule, evals):
    # NVIDIA NIM's free tier has quota to spare but is slow (5-15 s a call), then Gemini.
    llm_provider: str = "nvidia"  # nvidia | google_genai | ollama | anthropic
    llm_model: str = "nvidia/nemotron-3.5-lightning-30b-a3b"
    # Tried in order when the primary is overloaded (503) or rate-limited (429).
    # Format: "provider:model,provider:model". Entries whose provider has no key are skipped.
    llm_fallbacks: str = (
        "nvidia:nvidia/nemotron-3-ultra-550b-a55b,"
        "google_genai:gemini-3.5-flash-lite,google_genai:gemini-3.1-flash-lite,google_genai:gemini-3.8-flash"
    )
    # The public web demo, where a visitor is watching: Gemini first (about 6 s a run when it
    # has quota), NIM when Gemini is out of quota or overloaded.
    demo_llm_chain: str = (
        "google_genai:gemini-3.5-flash-lite,google_genai:gemini-3.1-flash-lite,"
        "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b"
    )
    llm_free_tier: bool = True
    llm_timeout_s: float = 40  # per model call; prod sets 20 so a stuck model hands over sooner
    llm_max_retries: int = 1
    # Let a model pick the deadline where a cell holds more than one date ("was Dec 18, now Dec 28").
    # Off, or no answer: such a date stays unread and goes to a person.
    ai_date_reading: bool = True
    # Only models that passed `python -m evals.date_reading` (no wrong date, several runs in a row).
    date_reading_chain: str = "google_genai:gemini-3.1-flash-lite"
    nvidia_api_key: str = ""  # build.nvidia.com, free tier
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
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
    slack_ops_lead_ids: str = ""  # comma-separated Slack user IDs that may decide real drafts

    # Google
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_sheets_api_key: str = ""
    demo_sheet_id: str = ""
    ops_lead_emails: str = ""

    # Security
    session_secret: str = ""
    fernet_key: str = ""
    turnstile_secret_key: str = ""
    cron_secret: str = ""
    demo_runs_per_ip_per_hour: int = 5
    new_sandboxes_per_ip_per_hour: int = 60  # far above a person; stops a script filling the database
    demo_recorded_runs_per_day: int = 200  # runs without the bot check, all visitors together
    daily_llm_request_budget: int = 400

    # Observability
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    # Fault injection (local demo + tests only)
    fault_crash_after_provider_send: bool = False

    @property
    def is_prod(self) -> bool:
        """Also true on any hosting platform, so forgetting ENV=prod can't switch the checks off."""
        return self.env == "prod" or bool(os.environ.get("VERCEL") or os.environ.get("K_SERVICE"))

    def unsafe(self) -> list[str]:
        """What would leave a deployment open: forged logins, unsigned jobs, public cleanup."""
        out = []
        if len(self.session_secret) < 16 or self.session_secret == DEFAULT_SESSION_SECRET:
            out.append("SESSION_SECRET must be set to a random value")
        if len(self.cron_secret) < 8:
            out.append("CRON_SECRET must be set")
        for name in ("qstash_current_signing_key", "qstash_next_signing_key"):
            if not getattr(self, name) or getattr(self, name) in QSTASH_DEV_KEYS:
                out.append(f"{name.upper()} must be set to the real key, not the local dev one")
        if not self.turnstile_secret_key:
            out.append("TURNSTILE_SECRET_KEY must be set")
        return out

    def require_safe(self) -> None:
        if self.is_prod and self.unsafe():
            raise UnsafeConfig("refusing to start: " + "; ".join(self.unsafe()))

    @property
    def signing_secret(self) -> str:
        if self.session_secret and self.session_secret != DEFAULT_SESSION_SECRET:
            return self.session_secret
        if self.is_prod:
            raise UnsafeConfig("SESSION_SECRET must be set to a random value")
        return _dev_secret()

    @property
    def slack_leads(self) -> set[str]:
        return {x.strip() for x in self.slack_ops_lead_ids.split(",") if x.strip()}

    @property
    def ops_leads(self) -> set[str]:
        return {e.strip().lower() for e in self.ops_lead_emails.split(",") if e.strip()}


@lru_cache
def _dev_secret() -> str:
    """Local development without a SESSION_SECRET: a random one, kept so sessions survive restarts."""
    path = Path(__file__).parents[2] / ".dev-session-secret"
    try:
        if path.exists() and len(path.read_text()) >= 32:
            return path.read_text()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            secret = secrets.token_urlsafe(32)
            f.write(secret)
        return secret
    except OSError:
        return secrets.token_urlsafe(32)


@lru_cache
def get_settings() -> Settings:
    return Settings()
