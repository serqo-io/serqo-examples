"""Minimal Serqo Google web rank tracker (standard library only).

Reads keywords from CLI arguments or a text file, queries ``POST /v1/search``
on the Serqo Search API for each keyword in a fixed country/language market,
locates the target domain (or URL path) in the organic results, and writes
one CSV row per keyword.

Design constraints:
- No third-party dependencies; HTTP, JSON and CSV use the Python stdlib.
- The Serqo API origin is fixed at ``https://api.serqo.io``; it cannot be
  overridden through the CLI or environment. Tests monkeypatch the
  module-level ``API_BASE_URL`` constant to point at a local mock server.
- The API key is read from ``SERQO_API_KEY`` (preferred) or ``SERP_API_KEY``
  and is only sent in the ``x-api-key`` header. It is never written to CSV,
  logs or error messages.
- Real network requests only happen when the CLI is invoked with a valid key.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import socket
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

# Official Serqo API origin. This is intentionally not user-configurable;
# offline tests monkeypatch this module-level constant.
API_BASE_URL = "https://api.serqo.io"
DEFAULT_TIMEOUT = 30.0
MAX_START = 1_000_000
MAX_ERROR_MESSAGE = 400
USER_AGENT = "serqo-rank-tracker-example/1.0"

# CSV column order is part of the example's output contract.
CSV_COLUMNS = (
    "keyword",
    "domain",
    "gl",
    "hl",
    "rank",
    "matched_url",
    "matched_title",
    "checked_at",
    "pages_checked",
    "status",
    "error_type",
    "http_status",
    "error_message",
)


class ConfigError(Exception):
    """Invalid CLI/library configuration (missing key, bad market, bad range)."""


class TrackerError(Exception):
    """Per-keyword failure that is classified into a CSV error row."""

    def __init__(self, error_type: str, message: str, http_status: int | None = None):
        self.error_type = error_type
        self.message = _truncate(message)
        self.http_status = http_status
        super().__init__(self.message)


def _truncate(message: str, limit: int = MAX_ERROR_MESSAGE) -> str:
    """Collapse whitespace and bound error text so CSV rows stay readable."""
    compact = " ".join(str(message).split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3].rstrip() + "..."


def utc_now() -> str:
    """Return the current UTC timestamp in ISO 8601 ``...Z`` form."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class Target:
    """Normalized target host plus an optional path prefix."""

    host: str
    path: str = ""

    @property
    def display(self) -> str:
        return f"{self.host}{self.path}"


def parse_target(raw: str) -> Target:
    """Normalize a domain or URL into a host and optional path prefix.

    ``example.com``, ``https://www.example.com/`` and
    ``https://example.com/docs`` are all accepted. The path is only kept when
    it is not the site root, and trailing slashes are removed so path matching
    is predictable (see ``matches_target``).
    """
    value = (raw or "").strip()
    if not value:
        raise ValueError("--domain must not be empty")
    candidate = value if "://" in value else f"//{value}"
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or any(ch.isspace() for ch in host):
        raise ValueError(f"invalid domain or URL: {raw!r}")
    path = parsed.path or ""
    if path == "/":
        path = ""
    if path:
        if not path.startswith("/"):
            path = "/" + path
        path = path.rstrip("/")
    return Target(host=host, path=path)


def _host_and_path(url: str) -> tuple[str, str]:
    """Extract a lowercase hostname and path from a result URL."""
    parsed = urlparse(url)
    return (parsed.hostname or "").lower().rstrip("."), parsed.path or ""


def matches_target(target: Target, url: str | None, domain: str | None = None) -> bool:
    """Check whether a result belongs to the target host boundary.

    Host matching is exact or a true subdomain (``blog.example.com`` matches
    ``example.com``), never a substring match, so ``notexample.com`` and
    ``example.com.evil.test`` are rejected. When the target includes a path,
    the result path must equal it or continue at a segment boundary.
    """
    host = ""
    path = ""
    if url:
        host, path = _host_and_path(url)
    if not host and domain:
        host = str(domain).strip().lower().rstrip(".")
    if not host:
        return False
    if host != target.host and not host.endswith("." + target.host):
        return False
    if target.path:
        return path == target.path or path.startswith(target.path + "/")
    return True


def load_api_key(environ: Mapping[str, str] | None = None) -> str:
    """Read the API key from the environment without ever logging its value.

    ``SERQO_API_KEY`` matches the official Python SDK and docs;
    ``SERP_API_KEY`` is accepted as a fallback for the rank-tracking tutorial.
    """
    env = os.environ if environ is None else environ
    for name in ("SERQO_API_KEY", "SERP_API_KEY"):
        value = (env.get(name) or "").strip()
        if value:
            return value
    raise ConfigError(
        "SERQO_API_KEY (or SERP_API_KEY) is not set. Create a key at "
        "https://serqo.io/console/keys and export it in your shell."
    )


def load_keywords(keyword_args: Sequence[str], files: Sequence[str]) -> list[str]:
    """Collect keywords from ``--keyword`` values and ``--keywords-file`` paths.

    Blank lines and lines starting with ``#`` are ignored. Duplicate keywords
    are removed while preserving the first occurrence order.
    """
    collected: list[str] = []

    def add(value: str) -> None:
        text = value.strip()
        if text:
            collected.append(text)

    for value in keyword_args:
        add(value)
    for file_path in files:
        # utf-8-sig tolerates files saved with a BOM by common editors.
        with open(file_path, "r", encoding="utf-8-sig") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                add(stripped)
    return list(dict.fromkeys(collected))


def validate_options(gl: str, hl: str, start: int, pages: int) -> tuple[str, str, int, int]:
    """Validate query options shared by the CLI and library boundary."""
    market = (gl or "").strip().lower()
    if not re.fullmatch(r"[a-z]{2}", market):
        raise ConfigError('--gl must be a two-letter lowercase country code such as "us"')
    language = (hl or "").strip().lower()
    if not language or any(ch.isspace() for ch in language):
        raise ConfigError('--hl must be a language code such as "en"')
    if isinstance(start, bool) or not isinstance(start, int) or start < 0 or start > MAX_START:
        raise ConfigError(f"--start must be an integer between 0 and {MAX_START}")
    if isinstance(pages, bool) or not isinstance(pages, int) or pages < 1:
        raise ConfigError("--pages must be an integer >= 1")
    return market, language, start, pages


def _validate_next_start(value: Any, previous_start: int) -> bool:
    """Return True when pagination.nextStart is a safe increasing offset."""
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value > previous_start
        and value <= MAX_START
    )


def _make_row(
    keyword: str,
    target: Target,
    gl: str,
    hl: str,
    *,
    status: str,
    rank: int | None = None,
    matched_url: str = "",
    matched_title: str = "",
    pages_checked: int = 0,
    error_type: str = "",
    http_status: int | None = None,
    error_message: str = "",
) -> dict[str, Any]:
    """Build one CSV-ready row; ``None`` values become empty CSV cells."""
    return {
        "keyword": keyword,
        "domain": target.display,
        "gl": gl,
        "hl": hl,
        "rank": rank,
        "matched_url": matched_url,
        "matched_title": matched_title,
        "checked_at": utc_now(),
        "pages_checked": pages_checked,
        "status": status,
        "error_type": error_type,
        "http_status": http_status,
        "error_message": error_message,
    }


class RankTracker:
    """Serqo Search API client that locates a target in organic results.

    The client always targets the official Serqo API origin
    (``https://api.serqo.io``); no base URL configuration is exposed.

    Args:
        api_key: Serqo API key sent via ``x-api-key``.
        timeout: Socket timeout in seconds per search request.
    """

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        key = (api_key or "").strip()
        if not key:
            raise ConfigError("API key is required (set SERQO_API_KEY or SERP_API_KEY)")
        if timeout <= 0:
            raise ConfigError("timeout must be > 0")
        self._api_key = key
        self._timeout = float(timeout)

    def check(
        self,
        keyword: str,
        target: str | Target,
        *,
        gl: str = "us",
        hl: str = "en",
        start: int = 0,
        pages: int = 1,
    ) -> dict[str, Any]:
        """Check one keyword and return a CSV row dict.

        Always returns a row: ``found`` with a real API ``position``,
        ``not_found`` with ``rank=None``, or ``error`` with a classified
        ``error_type``. Network/HTTP/parse failures are captured per keyword
        so batch runs can continue.
        """
        query = keyword.strip()
        if not query:
            raise ConfigError("keyword must not be empty")
        target_obj = target if isinstance(target, Target) else parse_target(target)
        market, language, start_offset, max_pages = validate_options(gl, hl, start, pages)

        current_start = start_offset
        last_start = start_offset
        cursor: str | None = None
        pages_checked = 0

        try:
            for page_number in range(1, max_pages + 1):
                pages_checked = page_number
                # Fixed Google web market request. `start` is omitted when it
                # is the default 0; `cursor` and `start` are never combined.
                body: dict[str, Any] = {
                    "q": query,
                    "engine": "google",
                    "type": "web",
                    "gl": market,
                    "hl": language,
                }
                if cursor is not None:
                    body["cursor"] = cursor
                elif current_start:
                    body["start"] = current_start

                payload = self._post_search(body)
                data = _validate_envelope(payload)
                results = data.get("results")
                if not isinstance(results, list):
                    raise TrackerError("parse_error", "Response data.results is not a list")

                match = _find_match(results, target_obj)
                if match is not None:
                    return _make_row(
                        query,
                        target_obj,
                        market,
                        language,
                        status="found",
                        rank=match["position"],
                        matched_url=match["url"],
                        matched_title=match["title"],
                        pages_checked=pages_checked,
                    )

                if page_number == max_pages:
                    break
                pagination = data.get("pagination")
                if not isinstance(pagination, dict) or pagination.get("hasNext") is not True:
                    break

                # Prefer the documented nextStart offset; fall back to the
                # opaque nextCursor only when no valid nextStart is provided.
                next_start = pagination.get("nextStart")
                next_cursor = pagination.get("nextCursor")
                if _validate_next_start(next_start, last_start):
                    current_start = next_start
                    last_start = next_start
                    cursor = None
                elif isinstance(next_cursor, str) and next_cursor.strip():
                    cursor = next_cursor.strip()
                else:
                    break

            return _make_row(
                query,
                target_obj,
                market,
                language,
                status="not_found",
                pages_checked=pages_checked,
            )
        except TrackerError as error:
            return _make_row(
                query,
                target_obj,
                market,
                language,
                status="error",
                pages_checked=pages_checked,
                error_type=error.error_type,
                http_status=error.http_status,
                error_message=error.message,
            )

    def _post_search(self, body: dict[str, Any]) -> Any:
        """POST ``/v1/search`` and translate transport errors into TrackerError."""
        endpoint = f"{API_BASE_URL.rstrip('/')}/v1/search"
        request = Request(
            endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
                "x-api-key": self._api_key,
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self._timeout) as response:
                raw = response.read()
        except HTTPError as error:
            raise self._http_error(error) from None
        except (TimeoutError, socket.timeout) as error:
            raise TrackerError(
                "timeout",
                f"Request timed out after {self._timeout:g}s",
            ) from None
        except URLError as error:
            reason = error.reason
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise TrackerError(
                    "timeout",
                    f"Request timed out after {self._timeout:g}s",
                ) from None
            raise TrackerError("network_error", f"Could not reach Serqo API: {reason}") from None
        except OSError as error:
            raise TrackerError("network_error", f"Network error: {error}") from None

        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise TrackerError("parse_error", f"Response is not valid JSON: {error}") from None

    def _http_error(self, error: HTTPError) -> TrackerError:
        """Build a TrackerError from a non-2xx response and its error envelope."""
        payload: Any = None
        try:
            payload = json.loads(error.read().decode("utf-8", errors="replace"))
        except Exception:
            payload = None
        finally:
            # HTTPError owns the response stream; close it to avoid ResourceWarning.
            error.close()

        code = ""
        message = ""
        retry_note = ""
        if isinstance(payload, dict):
            error_obj = payload.get("error")
            if isinstance(error_obj, dict):
                code = str(error_obj.get("code") or "")
                message = str(error_obj.get("message") or "")
                if error_obj.get("retryable") is True and error_obj.get("retryAfterMs") is not None:
                    retry_note = f" (retry after {error_obj.get('retryAfterMs')} ms)"
            elif payload.get("code"):
                code = str(payload.get("code"))
        if not message:
            message = str(error.reason or "")

        summary = f"HTTP {error.code}"
        if code:
            summary += f" {code}"
        if message:
            summary += f": {message}"
        summary += retry_note
        return TrackerError("http_error", summary, http_status=int(error.code))


def _validate_envelope(payload: Any) -> dict[str, Any]:
    """Validate the standard Serqo response envelope and return ``data``."""
    if not isinstance(payload, dict):
        raise TrackerError("parse_error", "Response body is not a JSON object")
    if payload.get("success") is not True:
        error_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        code = str(error_obj.get("code") or "INVALID_RESPONSE")
        message = str(error_obj.get("message") or "Serqo API returned success=false")
        raise TrackerError("parse_error", f"{code}: {message}")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise TrackerError("parse_error", "Response data is missing or not an object")
    return data


def _find_match(results: list[Any], target: Target) -> dict[str, Any] | None:
    """Return the first matching organic result with its API position.

    ``position`` is required by the API contract; if a matched item lacks a
    valid positive integer position, raise parse_error instead of inventing a
    rank from list order.
    """
    for item in results:
        if not isinstance(item, dict):
            raise TrackerError("parse_error", "Result item is not a JSON object")
        url = item.get("url") if isinstance(item.get("url"), str) else None
        domain = item.get("domain") if isinstance(item.get("domain"), str) else None
        if not matches_target(target, url, domain):
            continue
        position = item.get("position")
        if (
            isinstance(position, bool)
            or not isinstance(position, int)
            or position < 1
        ):
            raise TrackerError(
                "parse_error",
                f"Matched result is missing a valid integer position (url={url or domain or 'unknown'})",
            )
        title = item.get("title") if isinstance(item.get("title"), str) else ""
        return {
            "position": position,
            "url": url or (f"https://{domain}" if domain else ""),
            "title": title,
        }
    return None


def write_csv(rows: Sequence[Mapping[str, Any]], output_path: str | None = None) -> None:
    """Write rows to ``output_path``, or to stdout when no path is given."""
    if output_path:
        path = Path(output_path)
        if path.parent and str(path.parent) not in ("", "."):
            path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as handle:
            _write_csv_rows(rows, handle)
    else:
        _write_csv_rows(rows, sys.stdout)


def _write_csv_rows(rows: Sequence[Mapping[str, Any]], handle: Any) -> None:
    writer = csv.DictWriter(
        handle,
        fieldnames=list(CSV_COLUMNS),
        lineterminator="\n",
        extrasaction="raise",
    )
    writer.writeheader()
    for row in rows:
        writer.writerow({column: "" if row.get(column) is None else row.get(column) for column in CSV_COLUMNS})


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser with examples in ``--help``."""
    parser = argparse.ArgumentParser(
        prog="python3 rank_tracker.py",
        description=(
            "Check where a domain ranks in Google web results with the Serqo Search API "
            "and write one CSV row per keyword."
        ),
        epilog=(
            "Examples:\n"
            "  export SERQO_API_KEY=your-key\n"
            "  python3 rank_tracker.py --keyword \"best database\" --domain example.com --output ranks.csv\n"
            "  python3 rank_tracker.py --keywords-file keywords.txt --domain example.com --gl us --hl en --pages 2\n"
            "\n"
            "The key is read from SERQO_API_KEY (or SERP_API_KEY) and never written to CSV or logs."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--keyword",
        action="append",
        default=[],
        metavar="TEXT",
        help="Keyword to check. Repeat for multiple keywords.",
    )
    parser.add_argument(
        "--keywords-file",
        action="append",
        default=[],
        metavar="PATH",
        help="UTF-8 file with one keyword per line; blank lines and # comments are ignored. Repeatable.",
    )
    parser.add_argument(
        "--domain",
        required=True,
        metavar="DOMAIN_OR_URL",
        help="Target domain or URL, e.g. example.com or https://example.com/docs.",
    )
    parser.add_argument("--gl", default="us", help="Two-letter market country code (default: us).")
    parser.add_argument("--hl", default="en", help="Interface language code (default: en).")
    parser.add_argument(
        "--start",
        type=int,
        default=0,
        help=f"Initial result offset, 0-{MAX_START} (default: 0). Follow-up pages use API nextStart.",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=1,
        metavar="N",
        help="Maximum result pages per keyword (default: 1). Each page is a billed request.",
    )
    parser.add_argument(
        "--output",
        metavar="PATH",
        help="Write CSV to this path. Without it, CSV is printed to stdout.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        metavar="SECONDS",
        help=f"Per-request timeout in seconds (default: {DEFAULT_TIMEOUT:g}).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point.

    Exit codes: 0 when every row is found/not_found, 1 when at least one row
    is an error, 2 for configuration or input errors (including missing key).
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        market, language, start, pages = validate_options(args.gl, args.hl, args.start, args.pages)
        target = parse_target(args.domain)
        api_key = load_api_key()
        keywords = load_keywords(args.keyword, args.keywords_file)
        if not keywords:
            raise ConfigError("No keywords provided; use --keyword or --keywords-file")
        tracker = RankTracker(api_key=api_key, timeout=args.timeout)
    except (ConfigError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    rows = [
        tracker.check(
            keyword,
            target,
            gl=market,
            hl=language,
            start=start,
            pages=pages,
        )
        for keyword in keywords
    ]

    try:
        write_csv(rows, args.output)
    except OSError as error:
        print(f"error: could not write CSV: {error}", file=sys.stderr)
        return 2

    errors = sum(1 for row in rows if row["status"] == "error")
    found = sum(1 for row in rows if row["status"] == "found")
    not_found = len(rows) - found - errors
    print(
        f"Checked {len(rows)} keyword(s): {found} found, {not_found} not found, {errors} error(s).",
        file=sys.stderr,
    )
    if args.output:
        print(f"CSV written to {args.output}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
