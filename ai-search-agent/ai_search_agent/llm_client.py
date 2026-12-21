"""Minimal OpenAI-compatible chat completions client using stdlib urllib.

``LLM_BASE_URL`` should be the API base, for example
``https://api.openai.com/v1``; ``/chat/completions`` is appended unless the
URL already ends with that path. The API key is sent only as an
``Authorization: Bearer`` header and is redacted from every error message.
"""

from __future__ import annotations

from typing import Any
from urllib.request import OpenerDirector

from .errors import (
    ConfigError,
    LLMError,
    LLMHttpError,
    LLMResponseError,
    LLMTimeoutError,
    redact_secrets,
)
from .http_client import (
    TransportHTTPError,
    TransportNetworkError,
    TransportResponseError,
    TransportTimeout,
    post_json,
)


def build_chat_endpoint(base_url: str) -> str:
    """Resolve the chat completions endpoint from an API base URL."""
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


class ChatCompletionClient:
    """Calls ``POST {LLM_BASE_URL}/chat/completions`` once per question."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 30.0,
        opener: OpenerDirector | None = None,
    ):
        missing = [
            name
            for name, value in (
                ("LLM_BASE_URL", base_url),
                ("LLM_API_KEY", api_key),
                ("LLM_MODEL", model),
            )
            if not isinstance(value, str) or not value.strip()
        ]
        if missing:
            raise ConfigError("Missing LLM configuration: " + ", ".join(missing) + ".")

        self._base_url = base_url.strip().rstrip("/")
        self._api_key = api_key.strip()
        self._model = model.strip()
        self._timeout = timeout
        self._opener = opener
        self._endpoint = build_chat_endpoint(self._base_url)

    def complete(self, messages: list[dict[str, str]]) -> str:
        """Send chat messages and return the assistant text.

        Raises:
            LLMTimeoutError, LLMError, LLMHttpError, or LLMResponseError for
            transport, HTTP, or response-shape failures.
        """
        payload = {"model": self._model, "messages": messages}
        headers = {"Authorization": f"Bearer {self._api_key}"}

        # --- Transport call with domain error mapping. ---
        try:
            body = post_json(
                self._endpoint,
                payload,
                headers,
                self._timeout,
                opener=self._opener,
            )
        except TransportTimeout as error:
            raise LLMTimeoutError(
                f"LLM request timed out after {self._timeout:g}s."
            ) from error
        except TransportNetworkError as error:
            raise LLMError(
                redact_secrets(f"Could not reach the LLM endpoint: {error}", [self._api_key])
            ) from error
        except TransportHTTPError as error:
            raise self._http_error(error) from error
        except TransportResponseError as error:
            raise LLMResponseError(
                redact_secrets(
                    f"LLM endpoint returned an invalid response: {error}",
                    [self._api_key],
                )
            ) from error

        return self._extract_content(body)

    def _http_error(self, error: TransportHTTPError) -> LLMHttpError:
        """Translate a non-2xx response into an LLMHttpError without secrets."""
        body = error.body if isinstance(error.body, dict) else {}
        error_obj = body.get("error") if isinstance(body.get("error"), dict) else {}

        message = error_obj.get("message") or body.get("message")
        code = error_obj.get("code") or error_obj.get("type")
        code_text = str(code) if code is not None else None

        detail = f"LLM endpoint returned HTTP {error.status}"
        if code_text:
            detail += f" ({code_text})"
        if isinstance(message, str) and message.strip():
            detail += f": {message.strip()[:300]}"

        return LLMHttpError(
            redact_secrets(detail, [self._api_key]),
            status=error.status,
            code=code_text,
        )

    def _extract_content(self, body: dict[str, Any]) -> str:
        """Validate the chat completions response and return answer text."""
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMResponseError("LLM response did not include any choices.")
        first = choices[0]
        if not isinstance(first, dict):
            raise LLMResponseError("LLM response contains an invalid choice.")
        message = first.get("message")
        if not isinstance(message, dict):
            raise LLMResponseError("LLM response choice is missing message content.")

        content = message.get("content")
        # Some OpenAI-compatible servers return content as a list of parts.
        if isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if isinstance(part, str):
                    parts.append(part)
                elif (
                    isinstance(part, dict)
                    and part.get("type") in (None, "text")
                    and isinstance(part.get("text"), str)
                ):
                    parts.append(part["text"])
            content = "".join(parts)

        if not isinstance(content, str) or not content.strip():
            raise LLMResponseError("LLM response did not contain any answer text.")
        return content.strip()
