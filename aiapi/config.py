"""Application settings, loaded from environment variables / a local .env file."""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Higher number = more privileges. Roles are cumulative (admin can do everything).
ROLE_RANK: dict[str, int] = {"reader": 1, "editor": 2, "admin": 3}

INSECURE_DEFAULT_SECRET = "change-me-in-production-use-a-long-random-string"


@dataclass(frozen=True)
class ApiKeyEntry:
    subject: str
    key: str
    role: str


def parse_api_keys(raw: str) -> list[ApiKeyEntry]:
    """Parse ``subject:key:role,subject:key:role`` into entries (fail fast on bad input)."""
    entries: list[ApiKeyEntry] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        parts = [p.strip() for p in item.split(":")]
        if len(parts) != 3 or not all(parts):
            raise ValueError("API_KEYS entries must look like 'subject:key:role'")
        subject, key, role = parts
        if role not in ROLE_RANK:
            raise ValueError(f"Unknown role '{role}' in API_KEYS (use reader, editor or admin)")
        if len(key) < 8:
            raise ValueError("API keys must be at least 8 characters long")
        entries.append(ApiKeyEntry(subject=subject, key=key, role=role))
    return entries


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Orbit Docs AI API"
    app_env: str = "development"

    # Database
    database_url: str = "sqlite:///./data/app.db"

    # Authentication
    jwt_secret: str = INSECURE_DEFAULT_SECRET
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = Field(default=30, gt=0)
    # "subject:key:role" pairs separated by commas. Never commit real keys.
    api_keys: str = ""

    # AI provider ("mock" works offline; "openai" = any OpenAI-compatible HTTP API)
    ai_provider: Literal["mock", "openai"] = "mock"
    ai_api_key: str = ""
    ai_base_url: str = "https://api.openai.com/v1"
    ai_model: str = "gpt-4o-mini"
    provider_timeout_seconds: float = Field(default=15.0, gt=0)
    provider_max_retries: int = Field(default=2, ge=0, le=5)
    provider_backoff_seconds: float = Field(default=0.5, ge=0)

    # Rate limiting (per API key / token, falling back to client IP)
    rate_limit_enabled: bool = True
    rate_limit_requests: int = Field(default=60, ge=1)
    rate_limit_window_seconds: int = Field(default=60, ge=1)

    # Uploads
    upload_dir: str = "data/uploads"
    max_upload_bytes: int = Field(default=2_000_000, gt=0)

    @field_validator("api_keys")
    @classmethod
    def _validate_api_keys(cls, value: str) -> str:
        parse_api_keys(value)
        return value

    @property
    def api_key_entries(self) -> list[ApiKeyEntry]:
        return parse_api_keys(self.api_keys)

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"
