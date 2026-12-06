"""Runtime configuration (trimmed from Roselyn's ``Config``).

Only the knobs the identity engine reads survive. There is no config file yet:
``Config.load()`` returns defaults plus environment overrides.
"""

from __future__ import annotations

import os

from pydantic import BaseModel, ConfigDict, Field


def env_flag(name: str, default: bool = False) -> bool:
    """Read a boolean environment flag (``1/true/yes/on`` are truthy)."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class HTTPConfig(BaseModel):
    """Outbound HTTP client configuration."""

    timeout_seconds: int = Field(default=30, description="Request timeout")
    max_retries: int = Field(default=3, description="Maximum retry attempts")
    rate_limit_per_second: float | None = Field(
        default=None,
        description="Token-bucket rate limit per client instance",
    )


class IdentityConfig(BaseModel):
    """Identity-resolution feature flags."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    llm_candidate_suggestion_enabled: bool = Field(
        default=False,
        description=(
            "When True, an LLM may PROPOSE additional merge-candidate pairs the deterministic "
            "blockers miss. Proposals flow through the SAME corroborator gate (run_deep_dive) "
            "and the owner-confirmation bridge — never an auto-merge on the LLM alone. Off by "
            "default until validated."
        ),
    )


class Config(BaseModel):
    """Top-level configuration."""

    log_level: str = Field(default="WARNING", description="Log level for the package logger")
    http: HTTPConfig = Field(default_factory=HTTPConfig)
    identity: IdentityConfig = Field(default_factory=IdentityConfig)

    @classmethod
    def load(cls) -> Config:
        """Return defaults with environment overrides (``UNIVERSAL_CONTACTS_LOG_LEVEL``)."""
        level = os.environ.get("UNIVERSAL_CONTACTS_LOG_LEVEL", "").strip().upper()
        return cls(log_level=level) if level else cls()
