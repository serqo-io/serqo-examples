"""Error hierarchy and secret redaction for the AI search agent.

Every failure maps to a stable category and process exit code so callers can
tell configuration mistakes, search failures, empty results, and LLM failures
apart. Errors never carry API keys by design; ``redact_secrets`` is used as a
defense-in-depth pass on messages returned by remote services or unexpected
exceptions before anything is printed.
"""

from __future__ import annotations

from typing import Iterable

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_SEARCH = 3
EXIT_EMPTY = 4
EXIT_LLM = 5


class AgentError(Exception):
    """Base error with a stable category label and CLI exit code."""

    category = "error"
    exit_code = 1

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ConfigError(AgentError):
    """Missing or invalid environment configuration or options."""

    category = "config"
    exit_code = EXIT_CONFIG


class UsageError(AgentError):
    """Invalid command-line usage that was not rejected by argparse."""

    category = "usage"
    exit_code = EXIT_CONFIG


class SearchError(AgentError):
    """Base class for Serqo Search API failures."""

    category = "search"
    exit_code = EXIT_SEARCH


class SearchTimeoutError(SearchError):
    """The search request exceeded the configured timeout."""

    category = "search_timeout"


class SearchHttpError(SearchError):
    """The Serqo API returned a non-2xx response with an error envelope."""

    category = "search_http"

    def __init__(
        self,
        message: str,
        *,
        status: int,
        code: str | None = None,
        request_id: str | None = None,
        retryable: bool = False,
        retry_after_ms: int | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        self.request_id = request_id
        self.retryable = retryable
        self.retry_after_ms = retry_after_ms


class SearchResponseError(SearchError):
    """The Serqo API response did not match the documented contract."""

    category = "search_response"


class EmptyResultsError(SearchError):
    """The search succeeded but returned no usable results; no answer is made."""

    category = "empty_results"
    exit_code = EXIT_EMPTY


class LLMError(AgentError):
    """Base class for OpenAI-compatible LLM endpoint failures."""

    category = "llm"
    exit_code = EXIT_LLM


class LLMTimeoutError(LLMError):
    """The LLM request exceeded the configured timeout."""

    category = "llm_timeout"


class LLMHttpError(LLMError):
    """The LLM endpoint returned a non-2xx response."""

    category = "llm_http"

    def __init__(self, message: str, *, status: int, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


class LLMResponseError(LLMError):
    """The LLM response did not contain a usable answer string."""

    category = "llm_response"


def redact_secrets(text: object, secrets: Iterable[str | None]) -> str:
    """Replace known secret values in ``text`` with ``***``.

    Secrets are matched longest-first so a key that is a prefix of another key
    cannot leave part of the longer key behind. Empty values are ignored.
    """
    result = str(text)
    cleaned = sorted({s.strip() for s in secrets if isinstance(s, str) and s.strip()}, key=len, reverse=True)
    for secret in cleaned:
        result = result.replace(secret, "***")
    return result
