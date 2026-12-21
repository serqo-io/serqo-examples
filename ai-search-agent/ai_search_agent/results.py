"""Extraction and trimming of Serqo organic web results.

Only three fields ever leave this module: title, url and snippet. Titles and
snippets are whitespace-collapsed and clipped so prompts stay small. Full web
pages are never fetched here or anywhere else in the example, so the agent
cannot present text that Serqo did not return.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from .errors import EmptyResultsError, SearchResponseError

MAX_TITLE_CHARS = 200
DEFAULT_MAX_RESULTS = 5
DEFAULT_MAX_SNIPPET_CHARS = 300


@dataclass(frozen=True)
class SearchResult:
    """One trimmed organic result. Index numbering is assigned by list order."""

    position: int | None
    title: str
    url: str
    snippet: str


def collapse_whitespace(value: object) -> str:
    """Collapse all runs of whitespace (including newlines) into single spaces."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def truncate_text(text: str, limit: int) -> str:
    """Clip ``text`` to at most ``limit`` characters, adding ``...`` if clipped."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return text[: limit - 3].rstrip() + "..."


def trim_results(
    envelope: dict[str, Any],
    *,
    max_results: int = DEFAULT_MAX_RESULTS,
    max_snippet_chars: int = DEFAULT_MAX_SNIPPET_CHARS,
) -> list[SearchResult]:
    """Extract up to ``max_results`` usable results from a Serqo envelope.

    Results without an http(s) URL are skipped, duplicate URLs are ignored,
    and only title/url/snippet are kept. Raises ``EmptyResultsError`` when no
    usable result exists, and ``SearchResponseError`` when the envelope shape
    is wrong.
    """
    data = envelope.get("data") if isinstance(envelope, dict) else None
    if not isinstance(data, dict):
        raise SearchResponseError("Serqo API response is missing the data object.")
    raw_results = data.get("results")
    if not isinstance(raw_results, list):
        raise SearchResponseError("Serqo API response is missing the data.results list.")
    if not raw_results:
        raise EmptyResultsError(
            "No search results were returned for this query; no answer was generated."
        )

    trimmed: list[SearchResult] = []
    seen_urls: set[str] = set()

    # --- Filter, dedupe, trim, and stop once the requested top-N is filled. ---
    for item in raw_results:
        if len(trimmed) >= max_results:
            break
        if not isinstance(item, dict):
            continue

        url = collapse_whitespace(item.get("url"))
        parsed = urlparse(url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            continue
        if url in seen_urls:
            continue
        seen_urls.add(url)

        title = truncate_text(collapse_whitespace(item.get("title")), MAX_TITLE_CHARS)
        snippet = truncate_text(collapse_whitespace(item.get("snippet")), max_snippet_chars)

        position = item.get("position")
        if not isinstance(position, int) or isinstance(position, bool):
            position = None

        trimmed.append(SearchResult(position=position, title=title, url=url, snippet=snippet))

    if not trimmed:
        raise EmptyResultsError(
            "Search results were returned, but none had a usable http(s) URL; "
            "no answer was generated."
        )
    return trimmed
