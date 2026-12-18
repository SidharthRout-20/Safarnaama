"""Safarnaama's settings: appcore's shared settings (database, LLM, CORS, security) plus Safarnaama's own.

Values come from environment variables or `products/safarnama/api/.env` (see `.env.example`).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import SettingsConfigDict

from appcore.settings import CoreSettings

API_DIR = Path(__file__).resolve().parents[2]  # products/safarnama/api


class SafarnamaSettings(CoreSettings):
    model_config = SettingsConfigDict(
        env_file=(API_DIR / ".env",), env_file_encoding="utf-8", extra="ignore", populate_by_name=True
    )

    app_name: str = "Safarnaama"
    # Local SQLite files when DATABASE_URL is unset. Trips live in the "tripweaver" store (its Postgres schema),
    # shared with the portfolio backend while both serve Safarnaama.
    data_dir: Path = API_DIR / "data"
    # Any localhost port during development; the deployed frontend is added with FRONTEND_URL / CORS_ORIGINS.
    cors_origin_regex: str = r"http://(localhost|127\.0\.0\.1)(:\d+)?"
    # Claude Haiku first, within this many US dollars a month (with ANTHROPIC_API_KEY); then Groq. 0 = Groq only.
    # See safarnama.paid.
    claude_budget_usd: float = Field(
        0.0, ge=0, le=100, validation_alias=AliasChoices("SAFARNAAMA_CLAUDE_BUDGET_USD", "claude_budget_usd")
    )
    # The key for GET /api/owner/stats (header X-Owner-Key): model calls, plans and feedback. Unset = stats off.
    owner_key: SecretStr | None = Field(None, validation_alias=AliasChoices("SAFARNAAMA_OWNER_KEY", "owner_key"))


@lru_cache
def get_settings() -> SafarnamaSettings:
    return SafarnamaSettings()
