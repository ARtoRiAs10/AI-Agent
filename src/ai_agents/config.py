"""Typed, validated configuration for every agent (fail-fast).

All settings come from environment variables so secrets never live in code.
See ``.env.example`` at the repo root for the full list. Invalid values raise
``ValueError`` immediately instead of failing mid-run.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
# NOTE: free-tier model availability changes upstream (the previous default
# started returning HTTP 404). Override with OPENROUTER_MODEL once you have
# verified a model; optionally set OPENROUTER_FALLBACK_MODEL as a 404 backup.
DEFAULT_MODEL = "meta-llama/llama-3.3-70b-instruct:free"


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


def _env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


@dataclass(frozen=True)
class Settings:
    """Runtime settings. ``api_key`` is a secret: never log it (see
    :func:`ai_agents.observability.redact`)."""

    api_key: str | None = None
    model: str = DEFAULT_MODEL
    fallback_model: str | None = None
    base_url: str = DEFAULT_BASE_URL
    timeout_s: float = 60.0
    max_retries: int = 3
    backoff_base_s: float = 0.5
    max_turns: int = 8
    force_mock: bool = False

    @property
    def mock(self) -> bool:
        """Mock (offline, deterministic) mode: forced, or no key configured."""
        return self.force_mock or not self.api_key

    @classmethod
    def from_env(cls) -> Settings:
        api_key = os.environ.get("OPENROUTER_API_KEY") or None
        model = (os.environ.get("OPENROUTER_MODEL") or DEFAULT_MODEL).strip()
        if not model:
            raise ValueError("OPENROUTER_MODEL must not be empty")
        fallback = (os.environ.get("OPENROUTER_FALLBACK_MODEL") or "").strip() or None
        base_url = (os.environ.get("OPENROUTER_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        if not base_url.startswith(("https://", "http://")):
            raise ValueError(f"OPENROUTER_BASE_URL must be an http(s) URL, got {base_url!r}")
        return cls(
            api_key=api_key,
            model=model,
            fallback_model=fallback,
            base_url=base_url,
            timeout_s=_env_float("AGENT_TIMEOUT_S", 60.0, 1.0, 600.0),
            max_retries=_env_int("AGENT_MAX_RETRIES", 3, 0, 10),
            backoff_base_s=_env_float("AGENT_BACKOFF_BASE_S", 0.5, 0.0, 60.0),
            max_turns=_env_int("AGENT_MAX_TURNS", 8, 1, 50),
            force_mock=_env_bool("AGENT_MOCK"),
        )

    def __repr__(self) -> str:  # keep the secret out of logs/reprs
        return (
            f"Settings(model={self.model!r}, fallback_model={self.fallback_model!r}, "
            f"base_url={self.base_url!r}, timeout_s={self.timeout_s}, "
            f"max_retries={self.max_retries}, max_turns={self.max_turns}, "
            f"mock={self.mock}, api_key={'***' if self.api_key else None})"
        )
