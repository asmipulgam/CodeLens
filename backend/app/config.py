"""Settings, read from environment variables (prefix CODELENS_) or a .env file.

Production refuses to start with development-only values (see `check_production_safety`).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CODELENS_", env_file=".env", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"

    # Where people open CodeLens (used for links back to the app and the MCP endpoint's allowed host).
    public_url: str = "http://localhost:5173"

    database_url: SecretStr = SecretStr("postgresql+psycopg://codelens:codelens@localhost:5433/codelens")
    redis_url: SecretStr = SecretStr("redis://localhost:6379/0")

    # ── Who is using CodeLens ──
    # There is no sign-in: every request acts as one built-in local user with these roles. Roles still decide
    # which data sources can be queried and what the app shows (see app/auth/roles.py).
    local_user_roles: list[str] = Field(default_factory=lambda: ["admin", "analyst"])

    # ── Answering questions ──
    # "standin" answers common questions without AI (until Azure OpenAI is set up); "azure_openai" uses
    # the company's Azure OpenAI deployment through its managed identity.
    llm_provider: Literal["standin", "azure_openai"] = "standin"
    azure_openai_endpoint: str | None = None  # https://<resource>.openai.azure.com
    azure_openai_deployment: str | None = None
    azure_openai_api_version: str = "2024-10-21"
    # Whether result rows (masked, at most 30) may be sent to the AI to write the summary. False = the
    # summary is written from a template and no result data ever reaches the model.
    ai_shares_result_rows: bool = True
    # Ask the person to confirm before running a query the database expects to read this many rows.
    confirm_rows_threshold: int = 5_000_000
    questions_per_minute: int = 20

    # ── MCP server (AI assistants such as Claude or Copilot asking questions through CodeLens) ──
    # Off by default: answers go to whichever AI model the employee's assistant uses, so only turn it on
    # once the company has approved those assistants.
    mcp_enabled: bool = False
    # At most this many result rows go back to the assistant (the rest stay in CodeLens).
    mcp_max_rows: int = Field(default=100, ge=1, le=1000)

    # ── Where data-source credentials are stored ──
    # azure_key_vault in production. "local" encrypts them into the app database (development only).
    secret_store: Literal["local", "azure_key_vault"] = "local"  # noqa: S105
    local_secrets_key: SecretStr | None = None  # base64 of 32 random bytes
    key_vault_url: str | None = None  # https://<vault-name>.vault.azure.net
    # Purge (not only soft-delete) secrets when a source is deleted. Needs the "purge" permission.
    key_vault_purge_on_delete: bool = False
    # Production refuses data sources on loopback / link-local addresses (protects services next to CodeLens).
    allow_local_source_hosts: bool = True

    @field_validator("public_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def public_origin(self) -> str:
        parts = urlsplit(self.public_url)
        return f"{parts.scheme}://{parts.netloc}"

    @property
    def mcp_url(self) -> str:
        return f"{self.public_url}/api/mcp"

    def check_production_safety(self) -> None:
        """Refuse to start in production with settings that are only acceptable on a laptop."""
        if not self.is_production:
            return
        problems: list[str] = []
        if not self.public_url.startswith("https://"):
            problems.append("CODELENS_PUBLIC_URL must use https")
        if self.secret_store != "azure_key_vault":  # noqa: S105
            problems.append("CODELENS_SECRET_STORE must be azure_key_vault")
        elif not (self.key_vault_url or "").startswith("https://"):
            problems.append("CODELENS_KEY_VAULT_URL must be set (https://<vault>.vault.azure.net)")
        if self.allow_local_source_hosts:
            problems.append("CODELENS_ALLOW_LOCAL_SOURCE_HOSTS must be false")
        if problems:
            raise RuntimeError("Unsafe production configuration: " + "; ".join(problems))


@lru_cache
def get_settings() -> Settings:
    return Settings()
