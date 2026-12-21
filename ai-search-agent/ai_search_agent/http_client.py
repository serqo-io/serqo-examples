"""Stdlib-only JSON-over-HTTP POST helper shared by the Serqo and LLM clients.

This module is transport-only: it translates urllib/socket failures into
typed transport exceptions and never interprets API semantics. Callers map
these exceptions to their own domain errors.

Design constraints:
- No automatic retries, because successful Serqo searches may consume credits.
- Response sizes are capped to keep malformed upstream replies from exhausting
  memory.
- Error messages mention only the target host, never headers or credentials.
"""

from __future__ import annotations

import http.client
import json
import socket
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import OpenerDirector, Request, build_opener

MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_ERROR_BODY_BYTES = 256 * 1024


class TransportError(Exception):
    """Base class for transport-level failures."""


class TransportTimeout(TransportError):
    """The request exceeded the configured timeout."""


class TransportNetworkError(TransportError):
    """DNS, connection, invalid URL, or other network-level failure."""


class TransportResponseError(TransportError):
    """The server replied with something that is not a JSON object."""


class TransportHTTPError(TransportError):
    """Non-2xx HTTP response, with its parsed JSON body when available."""

    def __init__(self, status: int, body: dict[str, Any] | None, text: str):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body
        self.text = text


def _parse_json_object(text: str) -> dict[str, Any] | None:
    """Return ``text`` parsed as a JSON object, or ``None`` when it is not one."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def post_json(
    url: str,
    payload: Mapping[str, Any],
    headers: Mapping[str, str],
    timeout: float,
    *,
    opener: OpenerDirector | None = None,
) -> dict[str, Any]:
    """POST a JSON body and return the decoded JSON object response.

    Args:
        url: Absolute http(s) endpoint URL.
        payload: JSON-serializable request body.
        headers: Extra request headers such as API key headers.
        timeout: Socket timeout in seconds.
        opener: Optional urllib opener; tests pass a proxy-free opener.

    Returns:
        The decoded response body, which must be a JSON object.

    Raises:
        TransportTimeout, TransportNetworkError, TransportHTTPError, or
        TransportResponseError for every failure mode. The function never
        retries the request.
    """
    host = urlparse(url).hostname or "configured endpoint"
    request_headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        **headers,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        request = Request(url, data=data, headers=request_headers, method="POST")
    except ValueError as error:
        # Do not echo the URL itself in case it contains userinfo.
        raise TransportNetworkError(f"invalid request URL for {host}") from error

    active_opener = opener or build_opener()

    # --- Perform the HTTP request and normalize transport failures. ---
    try:
        with active_opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise TransportResponseError(f"response from {host} is too large")
            charset = response.headers.get_content_charset() or "utf-8"
            try:
                text = raw.decode(charset)
            except (LookupError, UnicodeDecodeError) as error:
                raise TransportResponseError(f"response from {host} is not valid text") from error
    except HTTPError as error:
        # HTTPError doubles as a response; read a bounded error body for the
        # caller to parse, then close it.
        text = ""
        try:
            raw = error.read(MAX_ERROR_BODY_BYTES + 1)
            text = raw[:MAX_ERROR_BODY_BYTES].decode("utf-8", errors="replace")
        except OSError:
            text = ""
        finally:
            error.close()
        raise TransportHTTPError(error.code, _parse_json_object(text), text) from error
    except URLError as error:
        if isinstance(error.reason, (TimeoutError, socket.timeout)):
            raise TransportTimeout(f"request to {host} timed out after {timeout:g}s") from error
        raise TransportNetworkError(f"could not reach {host}: {error.reason}") from error
    except (TimeoutError, socket.timeout) as error:
        raise TransportTimeout(f"request to {host} timed out after {timeout:g}s") from error
    except http.client.HTTPException as error:
        raise TransportNetworkError(f"invalid HTTP response from {host}: {type(error).__name__}") from error
    except OSError as error:
        raise TransportNetworkError(f"could not reach {host}: {error}") from error

    # --- Decode the success body. ---
    try:
        value = json.loads(text)
    except json.JSONDecodeError as error:
        raise TransportResponseError(f"{host} returned a non-JSON response") from error
    if not isinstance(value, dict):
        raise TransportResponseError(f"{host} returned a JSON value that is not an object")
    return value
