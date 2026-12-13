"""SavingsTracker — Application configuration via environment variables."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigError(RuntimeError):
    """Required configuration is missing or invalid."""


def _dotenv_disabled() -> bool:
    """Return True when ``SAVINGSTRACKER_NO_DOTENV`` disables loading ``.env`` from cwd."""
    raw = os.environ.get("SAVINGSTRACKER_NO_DOTENV", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


class Settings(BaseSettings):
    """Application settings loaded from environment variables / .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Database ──────────────────────────────────────────
    database_url: str = (
        "postgresql+asyncpg://savingstracker:changeme@localhost:5432/savingstracker"
    )
    savingstracker_database_url: str = ""
    savingstracker_database_schema: str = ""
    db_pool_size: int = 20
    db_max_overflow: int = 30

    # ── Redis ─────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379/0"

    # ── Telegram (legacy global fallback; prefer per-household tokens) ──
    telegram_bot_token: str = ""
    # Comma-separated Telegram user IDs. Empty = any linked account.
    telegram_allowed_user_ids: str = ""
    # Comma-separated group/supergroup chat IDs. Empty = no group access.
    telegram_allowed_chat_ids: str = ""

    # ── Web auth (Google) ─────────────────────────────────
    google_client_id: str = ""
    google_client_secret: str = ""
    auth_secret_key: str = ""
    # Comma-separated Google emails that may sign in. Empty = any Google account
    # may create its own household. Non-empty = listed emails share the existing
    # household dashboard; unknown emails get 403. Household invites can still
    # add emails that are not on this list.
    allowed_emails: str = ""
    # Comma-separated Google emails that can list/delete other households.
    admin_emails: str = ""
    public_base_url: str = ""
    cors_extra_origins: str = ""

    # ── LLM (OpenRouter) ──────────────────────────────────
    openrouter_api_key: str = ""
    openrouter_model: str = "x-ai/grok-4.6"

    # ── Bank Connection (FinTS) ───────────────────────────
    fints_product_id: str = ""
    savingstracker_bank_blz: str = ""
    savingstracker_bank_login: str = ""
    savingstracker_bank_pin: str = ""
    savingstracker_fints_url: str = ""
    savingstracker_token_dir: str = ""
    savingstracker_state_dir: str = ""

    # ── Security ──────────────────────────────────────────
    encryption_key: str = ""

    # ── App Settings ──────────────────────────────────────
    log_level: str = "INFO"
    debug: bool = False

    @staticmethod
    def _email_set(raw: str) -> frozenset[str]:
        return frozenset(
            part.strip().lower()
            for part in raw.replace(";", ",").split(",")
            if part.strip()
        )

    @property
    def allowed_email_set(self) -> frozenset[str]:
        return self._email_set(self.allowed_emails)

    @property
    def admin_email_set(self) -> frozenset[str]:
        return self._email_set(self.admin_emails)

    @property
    def effective_database_url(self) -> str:
        """Database URL, preferring ``SAVINGSTRACKER_DATABASE_URL`` over ``DATABASE_URL``."""
        return (self.savingstracker_database_url or self.database_url).strip()

    @property
    def token_dir(self) -> Path:
        """Directory for FinTS state and pending TAN files.

        Prefers ``SAVINGSTRACKER_TOKEN_DIR``, falling back to ``SAVINGSTRACKER_STATE_DIR``
        and then ``$XDG_STATE_HOME/savingstracker`` (or ``~/.local/state/savingstracker``).
        """
        configured = (self.savingstracker_token_dir or self.savingstracker_state_dir).strip()
        if configured:
            return Path(configured).expanduser()
        xdg = os.environ.get("XDG_STATE_HOME", "").strip()
        base = Path(xdg) if xdg else Path.home() / ".local" / "state"
        return base / "savingstracker"

    @property
    def state_dir(self) -> Path:
        """Backwards-compatible alias for :attr:`token_dir`."""
        return self.token_dir

    @property
    def cors_origins(self) -> list[str]:
        origins = [
            "http://localhost:5173",
            "http://localhost:4173",
            "http://localhost:8000",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:4173",
            "http://127.0.0.1:8000",
        ]
        if self.public_base_url:
            origins.append(self.public_base_url.rstrip("/"))
        for part in self.cors_extra_origins.replace(";", ",").split(","):
            origin = part.strip().rstrip("/")
            if origin:
                origins.append(origin)
        return list(dict.fromkeys(origins))

    @property
    def sync_database_url(self) -> str:
        """Synchronous database URL for Alembic migrations."""
        return self.effective_database_url.replace("+asyncpg", "+psycopg2").replace(
            "postgresql+psycopg2", "postgresql+psycopg2"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance (call ``get_settings.cache_clear()`` in tests)."""
    if _dotenv_disabled():
        return Settings(_env_file=None)  # type: ignore[call-arg]
    return Settings()


settings = get_settings()
