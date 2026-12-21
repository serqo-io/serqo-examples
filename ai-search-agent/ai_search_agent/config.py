"""Environment-driven configuration for the AI search agent.

Environment variables:
- ``SERQO_API_KEY`` (preferred, used by the official Python SDK) or
  ``SERP_API_KEY`` (used in Serqo learn guides) for search authentication.
- ``SERQO_TIMEOUT`` for the per-request search timeout. The Serqo API origin
  is fixed at ``https://api.serqo.io`` and is not configurable.
- ``LLM_BASE_URL`` / ``LLM_API_KEY`` / ``LLM_MODEL`` / ``LLM_TIMEOUT`` for the
  optional OpenAI-compatible chat completions endpoint.

The config object holds secrets only for the lifetime of one CLI run; secrets
are never serialized or included in error messages.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import urlparse

from .errors import ConfigError

DEFAULT_SERQO_TIMEOUT = 15.0
DEFAULT_LLM_TIMEOUT = 30.0


@dataclass(frozen=True)
class Config:
    """Resolved runtime configuration for one agent invocation."""

    serqo_api_key: str
    serqo_timeout: float
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_timeout: float

    @property
    def llm_configured(self) -> bool:
        """True when all three required LLM settings are present."""
        return bool(self.llm_base_url and self.llm_api_key and self.llm_model)

    def missing_llm_fields(self) -> list[str]:
        """Return the names of missing LLM environment variables."""
        missing: list[str] = []
        if not self.llm_base_url:
            missing.append("LLM_BASE_URL")
        if not self.llm_api_key:
            missing.append("LLM_API_KEY")
        if not self.llm_model:
            missing.append("LLM_MODEL")
        return missing


def _clean(value: str | None) -> str:
    """Strip an environment value, treating None as empty."""
    return (value or "").strip()


def _validate_base_url(raw: str, name: str) -> str:
    """Validate an http(s) base URL and strip trailing slashes."""
    value = raw.strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigError(f"{name} must be a valid http(s) URL.")
    return value


def _parse_timeout(environ: Mapping[str, str], name: str, default: float) -> float:
    """Parse a positive timeout in seconds, raising ConfigError when invalid."""
    raw = _clean(environ.get(name))
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as error:
        raise ConfigError(f"{name} must be a positive number of seconds.") from error
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be a positive number of seconds.")
    return value


def load_config(environ: Mapping[str, str] | None = None) -> Config:
    """Build a Config from environment variables (defaults to ``os.environ``).

    ``SERQO_API_KEY`` takes precedence over ``SERP_API_KEY``. A missing search
    key is a configuration error; missing LLM settings are allowed so the CLI
    can still run with ``--no-llm``.
    """
    env = os.environ if environ is None else environ

    serqo_api_key = _clean(env.get("SERQO_API_KEY")) or _clean(env.get("SERP_API_KEY"))
    if not serqo_api_key:
        raise ConfigError(
            "SERQO_API_KEY (or SERP_API_KEY) is required. "
            "Create a key at https://serqo.io/console/keys."
        )

    llm_base_raw = _clean(env.get("LLM_BASE_URL"))
    llm_base_url = _validate_base_url(llm_base_raw, "LLM_BASE_URL") if llm_base_raw else ""

    return Config(
        serqo_api_key=serqo_api_key,
        serqo_timeout=_parse_timeout(env, "SERQO_TIMEOUT", DEFAULT_SERQO_TIMEOUT),
        llm_base_url=llm_base_url,
        llm_api_key=_clean(env.get("LLM_API_KEY")),
        llm_model=_clean(env.get("LLM_MODEL")),
        llm_timeout=_parse_timeout(env, "LLM_TIMEOUT", DEFAULT_LLM_TIMEOUT),
    )
