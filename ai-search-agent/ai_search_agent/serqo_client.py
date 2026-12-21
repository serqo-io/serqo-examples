"""Serqo Search API client (stdlib only) for ``POST /v1/search``.

Contract (from ``sdks/python/API.md`` and ``web/public/openapi.yaml``):
- The API key travels only in the ``x-api-key`` header.
- The JSON body uses ``q``, ``engine`` (``google``), ``type`` (``web``),
  ``gl`` and ``hl``.
- Success envelopes have ``success: true`` and ``data.results`` as a list.
- Error envelopes have ``success: false``, ``requestId`` and ``error`` with
  ``code``, ``message``, ``retryable`` and optional ``retryAfterMs``.

Search calls are not retried automatically because successful searches can
consume credits. Failures are mapped to typed search errors for the CLI.
"""

from __future__ import annotations

from typing import Any
from urllib.request import OpenerDirector

from .errors import (
    ConfigError,
    SearchError,
    SearchHttpError,
    SearchResponseError,
    SearchTimeoutError,
    redact_secrets,
)
from .http_client import (
    TransportHTTPError,
    TransportNetworkError,
    TransportResponseError,
    TransportTimeout,
    post_json,
)

DEFAULT_BASE_URL = "https://api.serqo.io"


def build_search_endpoint(base_url: str) -> str:
    """Resolve ``POST /v1/search`` from an origin or a base URL ending in /v1."""
    base = base_url.rstrip("/")
    if base.endswith("/v1"):
        return f"{base}/search"
    return f"{base}/v1/search"


class SerqoClient:
    """Thin client for one Google web search request.

    The API origin is fixed at ``https://api.serqo.io``. Offline tests
    monkeypatch the module-level ``DEFAULT_BASE_URL`` constant in-process;
    no environment variable or CLI flag can change it.
    """

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = 15.0,
        opener: OpenerDirector | None = None,
    ):
        if not isinstance(api_key, str) or not api_key.strip():
            raise ConfigError(
                "SERQO_API_KEY (or SERP_API_KEY) is required. "
                "Create a key at https://serqo.io/console/keys."
            )
        self._api_key = api_key.strip()
        self._timeout = timeout
        self._opener = opener
        self._endpoint = build_search_endpoint(DEFAULT_BASE_URL)

    def search(self, query: str, *, gl: str = "us", hl: str = "en") -> dict[str, Any]:
        """Run one Google web search and return the validated API envelope.

        Raises:
            SearchTimeoutError: request timed out.
            SearchError: network failure.
            SearchHttpError: non-2xx response with Serqo error fields.
            SearchResponseError: malformed or unsuccessful envelope.
        """
        payload = {
            "q": query,
            "engine": "google",
            "type": "web",
            "gl": gl,
            "hl": hl,
        }
        headers = {"x-api-key": self._api_key}

        # --- Transport call with domain error mapping. ---
        try:
            envelope = post_json(
                self._endpoint,
                payload,
                headers,
                self._timeout,
                opener=self._opener,
            )
        except TransportTimeout as error:
            raise SearchTimeoutError(
                f"Serqo search request timed out after {self._timeout:g}s."
            ) from error
        except TransportNetworkError as error:
            raise SearchError(
                redact_secrets(f"Could not reach the Serqo API: {error}", [self._api_key])
            ) from error
        except TransportHTTPError as error:
            raise self._http_error(error) from error
        except TransportResponseError as error:
            raise SearchResponseError(
                redact_secrets(f"Serqo API returned an invalid response: {error}", [self._api_key])
            ) from error

        # --- Envelope validation against the public contract. ---
        self._validate_envelope(envelope)
        return envelope

    def _http_error(self, error: TransportHTTPError) -> SearchHttpError:
        """Translate a non-2xx response into a structured SearchHttpError."""
        body = error.body if isinstance(error.body, dict) else {}
        error_obj = body.get("error") if isinstance(body.get("error"), dict) else {}

        code = error_obj.get("code") if isinstance(error_obj.get("code"), str) else None
        message = error_obj.get("message") if isinstance(error_obj.get("message"), str) else None
        request_id = body.get("requestId") if isinstance(body.get("requestId"), str) else None
        retryable = bool(error_obj.get("retryable", False))
        retry_after_ms = error_obj.get("retryAfterMs")
        if not isinstance(retry_after_ms, int) or isinstance(retry_after_ms, bool):
            retry_after_ms = None

        parts = [f"Serqo API returned HTTP {error.status}"]
        if code:
            parts.append(f"({code})")
        if message:
            parts.append(f": {message[:300]}")
        if request_id:
            parts.append(f" [requestId: {request_id}]")
        if retryable and retry_after_ms is not None:
            parts.append(f" (retryable after {retry_after_ms}ms)")

        return SearchHttpError(
            redact_secrets("".join(parts), [self._api_key]),
            status=error.status,
            code=code,
            request_id=request_id,
            retryable=retryable,
            retry_after_ms=retry_after_ms,
        )

    def _validate_envelope(self, envelope: dict[str, Any]) -> None:
        """Check the minimum search envelope fields the agent relies on."""
        if envelope.get("success") is not True:
            error_obj = envelope.get("error") if isinstance(envelope.get("error"), dict) else {}
            code = error_obj.get("code") if isinstance(error_obj.get("code"), str) else None
            detail = f" ({code})" if code else ""
            raise SearchResponseError(
                redact_secrets(
                    f"Serqo API did not report success{detail}.",
                    [self._api_key],
                )
            )
        data = envelope.get("data")
        if not isinstance(data, dict):
            raise SearchResponseError("Serqo API response is missing the data object.")
        if not isinstance(data.get("results"), list):
            raise SearchResponseError("Serqo API response is missing the data.results list.")
