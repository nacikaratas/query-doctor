from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed, validated environment; the process fails fast on a bad value."""

    model_config = SettingsConfigDict(env_prefix="", extra="ignore")

    database_url: str = "postgresql://postgres:postgres@localhost:5432/shop"
    # EXPLAIN ANALYZE really runs the query: this is the hard stop.
    statement_timeout_ms: int = Field(default=15_000, ge=100, le=600_000)
    cors_origins: str = "http://localhost:3001"
    # Plan explanation: "template" is deterministic and needs no key; "openai" speaks the OpenAI chat
    # protocol, which Gemini, Groq and Ollama all expose (set LLM_BASE_URL accordingly).
    llm_provider: Literal["template", "openai"] = "template"
    llm_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = "gemini-2.0-flash"
    llm_timeout_seconds: float = Field(default=30.0, gt=0)
