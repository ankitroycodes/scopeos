"""Environment-driven configuration for ScopeOS.

Every setting can be overridden with an environment variable of the same name
in upper case (e.g. ``LLM_BASE_URL``).  A ``.env`` file at the project root is
loaded automatically.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- GitHub -----------------------------------------------------------
    github_token: str = ""
    github_api_url: str = "https://api.github.com"
    health_window_days: int = 30
    maintainer_reply_days: int = 14
    maintainer_sample_size: int = 5
    maintainer_min_replies: int = 2

    # --- LLM (OpenAI-compatible; cloud API, local runtime, or tunnel) -----
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "unused"
    llm_model: str = "qwen2.5:7b"
    # Only needed for Azure OpenAI deployments (appended as ?api-version=...).
    llm_api_version: str = ""
    llm_timeout_seconds: float = 120.0
    llm_max_concurrency: int = 4
    llm_json_mode: bool = True
    llm_temperature: float = 0.1
    # Character budget for the Repository Inspector prompt (system + user).
    # ~28,000 chars is roughly 7k tokens: safe for 8,192-context models while
    # leaving room for the structured JSON reply. Raise via
    # INSPECTOR_MAX_PROMPT_CHARS when serving a larger-context model.
    inspector_max_prompt_chars: int = 28000

    # --- Web search (optional stage) --------------------------------------
    tavily_api_key: str = ""

    # --- Supabase (optional persistence) ----------------------------------
    supabase_url: str = ""
    # Accept both the Supabase dashboard's conventional name and the older
    # shorter name used in earlier ScopeOS docs.
    supabase_service_key: str = Field(
        default="",
        validation_alias=AliasChoices(
            "SUPABASE_SERVICE_ROLE_KEY",
            "SUPABASE_SERVICE_KEY",
            "supabase_service_role_key",
            "supabase_service_key",
        ),
    )
    cache_ttl_hours: int = 24

    # --- Settings persistence ---------------------------------------------
    # Where the in-app Settings tab writes values (defaults to project .env).
    settings_file: str = str(PROJECT_ROOT / ".env")

    # --- Repo-first discovery / acceptance odds ---------------------------
    max_repo_queries: int = 3
    pr_sample_size: int = 10
    max_open_prs_per_repo: int = 100

    # --- Scan budgets -----------------------------------------------------
    max_repos_per_scan: int = 15
    # Health-check a wider candidate pool than the final repo cap so strict
    # deterministic health rules don't leave only a couple of repos per scan.
    max_repos_checked_per_scan: int = 60
    max_issues_per_scan: int = 40
    max_issues_per_repo: int = 10
    max_queries: int = 5
    # Wider discovery: larger search pages, pagination, and bounded search
    # concurrency (kept low so the GitHub search rate limit is respected).
    search_per_page: int = 100
    search_pages: int = 2
    search_concurrency: int = 3
    max_game_plans: int = 3
    game_plan_tree_entries: int = 120
    issue_body_limit: int = 4000
    retry_max_attempts: int = 3

    # --- HTTP / CORS ------------------------------------------------------
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def supabase_configured(self) -> bool:
        return bool(self.supabase_url and self.supabase_service_key)

    @property
    def github_configured(self) -> bool:
        return bool(self.github_token)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Used by tests after patching the environment."""
    get_settings.cache_clear()
