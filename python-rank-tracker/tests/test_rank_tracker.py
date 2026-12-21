"""Offline tests for the Python rank tracker example.

All HTTP behavior is served by a local ThreadingHTTPServer bound to
127.0.0.1 with an ephemeral port; no external network is used. The mock
server records request paths, headers and JSON bodies so tests can assert the
real Serqo API contract (``x-api-key``, ``q/engine/type/gl/hl/start/cursor``).
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parents[1]
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import rank_tracker as rt  # noqa: E402


class _MockHandler(BaseHTTPRequestHandler):
    """Serve queued responses per keyword and record every incoming request."""

    server_version = "MockSerqo/1.0"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        state = self.server.state  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or "0")
        raw_body = self.rfile.read(length)
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            body = None
        state["requests"].append(
            {
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": body,
            }
        )
        keyword = body.get("q") if isinstance(body, dict) else None
        queue = state["queues"].get(keyword) or []
        if not queue:
            payload = json.dumps(
                {"success": False, "error": {"code": "UNEXPECTED", "message": "no mock response"}}
            ).encode("utf-8")
            self._send(500, payload)
            return
        spec = queue.pop(0)
        delay = float(spec.get("delay", 0.0))
        if delay > 0:
            time.sleep(delay)
        raw = spec.get("raw")
        if raw is None:
            payload = json.dumps(spec.get("body", {})).encode("utf-8")
        elif isinstance(raw, str):
            payload = raw.encode("utf-8")
        else:
            payload = raw
        self._send(int(spec.get("status", 200)), payload, spec.get("content_type", "application/json"))

    def _send(self, status: int, payload: bytes, content_type: str = "application/json") -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            # The client may have already timed out; nothing left to do.
            pass


class MockSerpServer:
    """Context manager wrapping a local mock Serqo API server."""

    def __init__(self) -> None:
        self.state: dict[str, object] = {"requests": [], "queues": {}}
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
        self.httpd.daemon_threads = True
        self.httpd.state = self.state  # type: ignore[attr-defined]
        self.thread = threading.Thread(
            target=lambda: self.httpd.serve_forever(poll_interval=0.05),
            daemon=True,
        )
        self._origin_patch = None

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def requests(self) -> list[dict[str, object]]:
        return self.state["requests"]  # type: ignore[return-value]

    def enqueue(
        self,
        keyword: str,
        *,
        body: object | None = None,
        status: int = 200,
        raw: str | None = None,
        delay: float = 0.0,
    ) -> None:
        queues = self.state["queues"]  # type: ignore[assignment]
        queues.setdefault(keyword, []).append(  # type: ignore[union-attr]
            {"body": body, "status": status, "raw": raw, "delay": delay}
        )

    def __enter__(self) -> "MockSerpServer":
        # The public CLI/client fixes the API origin; tests point the
        # module-level constant at this local mock server only.
        self._origin_patch = mock.patch.object(rt, "API_BASE_URL", self.base_url)
        self._origin_patch.start()
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        if self._origin_patch is not None:
            self._origin_patch.stop()
            self._origin_patch = None


def envelope(
    results: list[dict],
    *,
    has_next: bool = False,
    next_start: int | None = None,
    next_cursor: str | None = None,
) -> dict:
    """Build a realistic Serqo /v1/search success envelope."""
    pagination: dict[str, object] = {
        "page": 1,
        "start": 0,
        "hasNext": has_next,
        "nextStart": next_start,
    }
    if next_cursor is not None:
        pagination["nextCursor"] = next_cursor
    return {
        "success": True,
        "requestId": "req_test",
        "data": {
            "engine": "google",
            "type": "web",
            "results": results,
            "pagination": pagination,
        },
        "meta": {"cache": "miss"},
    }


def result(position: int, url: str, title: str = "Result") -> dict:
    """Build one organic result item matching the public API schema."""
    host = url.split("/")[2] if "://" in url else ""
    return {
        "position": position,
        "type": "organic",
        "title": title,
        "url": url,
        "domain": host,
        "snippet": "Snippet text",
    }


class RankTrackerTestCase(unittest.TestCase):
    """Shared helpers for building trackers against the local mock server."""

    API_KEY = "test-secret-key"


class DomainMatchingTests(unittest.TestCase):
    def test_subdomain_boundaries_and_lookalikes(self) -> None:
        target = rt.parse_target("example.com")
        self.assertTrue(rt.matches_target(target, "https://example.com/page"))
        self.assertTrue(rt.matches_target(target, "https://www.example.com/page"))
        self.assertTrue(rt.matches_target(target, "https://blog.example.com/"))
        self.assertTrue(rt.matches_target(target, "https://EXAMPLE.COM./x"))
        # Substring / suffix lookalikes must not match.
        self.assertFalse(rt.matches_target(target, "https://notexample.com/"))
        self.assertFalse(rt.matches_target(target, "https://example.com.evil.test/"))
        self.assertFalse(rt.matches_target(target, "https://example.org/"))
        self.assertFalse(rt.matches_target(target, "https://example.com@evil.test/"))

    def test_specific_subdomain_does_not_match_parent(self) -> None:
        target = rt.parse_target("https://www.example.com/")
        self.assertTrue(rt.matches_target(target, "https://www.example.com/a"))
        self.assertFalse(rt.matches_target(target, "https://example.com/a"))

    def test_url_path_prefix_uses_segment_boundary(self) -> None:
        target = rt.parse_target("https://example.com/docs/")
        self.assertEqual(target.host, "example.com")
        self.assertEqual(target.path, "/docs")
        self.assertTrue(rt.matches_target(target, "https://example.com/docs"))
        self.assertTrue(rt.matches_target(target, "https://example.com/docs/guide"))
        self.assertTrue(rt.matches_target(target, "https://blog.example.com/docs/guide"))
        self.assertFalse(rt.matches_target(target, "https://example.com/docs-other"))
        self.assertFalse(rt.matches_target(target, "https://notexample.com/docs"))

    def test_domain_field_fallback_when_url_missing(self) -> None:
        target = rt.parse_target("example.com")
        self.assertTrue(rt.matches_target(target, None, "sub.example.com"))
        self.assertFalse(rt.matches_target(target, None, "badexample.com"))

    def test_parse_target_rejects_empty_or_invalid_values(self) -> None:
        with self.assertRaises(ValueError):
            rt.parse_target("   ")
        with self.assertRaises(ValueError):
            rt.parse_target("http://")


class RankTrackerTests(RankTrackerTestCase):
    def test_found_exact_result_and_request_contract(self) -> None:
        with MockSerpServer() as server:
            server.enqueue(
                "best database",
                body=envelope(
                    [
                        result(1, "https://other.example.org/db", "Other"),
                        result(2, "https://www.example.com/database", "Example DB"),
                    ]
                ),
            )
            tracker = rt.RankTracker(self.API_KEY, timeout=2)
            row = tracker.check("best database", "example.com", gl="us", hl="en")

        self.assertEqual(row["status"], "found")
        self.assertEqual(row["rank"], 2)
        self.assertEqual(row["matched_url"], "https://www.example.com/database")
        self.assertEqual(row["matched_title"], "Example DB")
        self.assertEqual(row["domain"], "example.com")
        self.assertEqual(row["pages_checked"], 1)
        self.assertEqual(row["error_type"], "")
        self.assertIsNone(row["http_status"])
        self.assertRegex(row["checked_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

        self.assertEqual(len(server.requests), 1)
        request = server.requests[0]
        self.assertEqual(request["path"], "/v1/search")
        self.assertEqual(request["headers"]["x-api-key"], self.API_KEY)
        self.assertEqual(request["headers"]["content-type"], "application/json")
        self.assertEqual(
            request["body"],
            {"q": "best database", "engine": "google", "type": "web", "gl": "us", "hl": "en"},
        )
        # The public API rejects unknown parameters such as `num`.
        self.assertNotIn("num", request["body"])

    def test_not_found_rejects_similar_domains_and_keeps_rank_null(self) -> None:
        with MockSerpServer() as server:
            server.enqueue(
                "rank check",
                body=envelope(
                    [
                        result(1, "https://notexample.com/"),
                        result(2, "https://example.com.evil.test/"),
                        result(3, "https://example.org/"),
                    ],
                    has_next=False,
                    next_start=None,
                ),
            )
            tracker = rt.RankTracker(self.API_KEY, timeout=2)
            row = tracker.check("rank check", "example.com")

        self.assertEqual(row["status"], "not_found")
        self.assertIsNone(row["rank"])
        self.assertEqual(row["matched_url"], "")
        self.assertEqual(row["pages_checked"], 1)
        self.assertEqual(len(server.requests), 1)

    def test_subdomain_result_matches_domain_target(self) -> None:
        with MockSerpServer() as server:
            server.enqueue(
                "subdomain",
                body=envelope([result(4, "https://docs.example.com/guide", "Docs")]),
            )
            tracker = rt.RankTracker(self.API_KEY, timeout=2)
            row = tracker.check("subdomain", "example.com")

        self.assertEqual(row["status"], "found")
        self.assertEqual(row["rank"], 4)
        self.assertEqual(row["matched_url"], "https://docs.example.com/guide")

    def test_pagination_uses_next_start_and_stops_when_found(self) -> None:
        with MockSerpServer() as server:
            server.enqueue(
                "paged keyword",
                body=envelope(
                    [result(1, "https://other.test/"), result(2, "https://another.test/")],
                    has_next=True,
                    next_start=10,
                ),
            )
            server.enqueue(
                "paged keyword",
                body=envelope(
                    [result(12, "https://example.com/deep", "Deep result")],
                    has_next=True,
                    next_start=20,
                ),
            )
            tracker = rt.RankTracker(self.API_KEY, timeout=2)
            row = tracker.check("paged keyword", "example.com", gl="de", hl="de", pages=5)

        self.assertEqual(row["status"], "found")
        self.assertEqual(row["rank"], 12)
        self.assertEqual(row["pages_checked"], 2)
        self.assertEqual(row["gl"], "de")
        self.assertEqual(row["hl"], "de")
        self.assertEqual(len(server.requests), 2)
        first, second = server.requests
        self.assertEqual(first["body"]["start"] if "start" in first["body"] else 0, 0)
        self.assertEqual(second["body"]["start"], 10)
        self.assertEqual(second["body"]["q"], "paged keyword")
        self.assertEqual(second["body"]["gl"], "de")
        self.assertEqual(second["body"]["hl"], "de")
        self.assertNotIn("cursor", second["body"])

    def test_initial_start_offset_is_sent_and_respected(self) -> None:
        with MockSerpServer() as server:
            server.enqueue("offset", body=envelope([], has_next=False, next_start=None))
            tracker = rt.RankTracker(self.API_KEY, timeout=2)
            row = tracker.check("offset", "example.com", start=20, pages=1)

        self.assertEqual(row["status"], "not_found")
        self.assertEqual(server.requests[0]["body"]["start"], 20)

    def test_max_pages_limit_does_not_request_extra_pages(self) -> None:
        with MockSerpServer() as server:
            server.enqueue(
                "limited",
                body=envelope([result(1, "https://other.test/")], has_next=True, next_start=10),
            )
            tracker = rt.RankTracker(self.API_KEY, timeout=2)
            row = tracker.check("limited", "example.com", pages=1)

        self.assertEqual(row["status"], "not_found")
        self.assertEqual(row["pages_checked"], 1)
        self.assertEqual(len(server.requests), 1)

    def test_invalid_or_non_increasing_next_start_stops_safely(self) -> None:
        with MockSerpServer() as server:
            server.enqueue(
                "stuck",
                body=envelope([], has_next=True, next_start=0),
            )
            tracker = rt.RankTracker(self.API_KEY, timeout=2)
            row = tracker.check("stuck", "example.com", pages=3)

        self.assertEqual(row["status"], "not_found")
        self.assertEqual(row["pages_checked"], 1)
        self.assertEqual(len(server.requests), 1)

    def test_cursor_pagination_used_when_next_start_missing(self) -> None:
        with MockSerpServer() as server:
            server.enqueue(
                "cursor keyword",
                body=envelope([], has_next=True, next_start=None, next_cursor="opaque-token"),
            )
            server.enqueue(
                "cursor keyword",
                body=envelope([result(7, "https://example.com/cursor")], has_next=False, next_start=None),
            )
            tracker = rt.RankTracker(self.API_KEY, timeout=2)
            row = tracker.check("cursor keyword", "example.com", pages=3)

        self.assertEqual(row["status"], "found")
        self.assertEqual(row["rank"], 7)
        self.assertEqual(row["pages_checked"], 2)
        second = server.requests[1]["body"]
        self.assertEqual(second["cursor"], "opaque-token")
        self.assertNotIn("start", second)

    def test_http_error_is_classified_without_leaking_key(self) -> None:
        error_body = {
            "success": False,
            "requestId": "req_err",
            "error": {
                "code": "UNAUTHORIZED",
                "message": "Invalid API key",
                "retryable": False,
            },
        }
        with MockSerpServer() as server:
            server.enqueue("auth fail", status=401, body=error_body)
            tracker = rt.RankTracker(self.API_KEY, timeout=2)
            row = tracker.check("auth fail", "example.com")

        self.assertEqual(row["status"], "error")
        self.assertEqual(row["error_type"], "http_error")
        self.assertEqual(row["http_status"], 401)
        self.assertIn("HTTP 401", row["error_message"])
        self.assertIn("UNAUTHORIZED", row["error_message"])
        self.assertIn("Invalid API key", row["error_message"])
        self.assertIsNone(row["rank"])
        self.assertNotIn(self.API_KEY, row["error_message"])

    def test_timeout_is_classified(self) -> None:
        with MockSerpServer() as server:
            server.enqueue("slow keyword", body=envelope([]), delay=0.4)
            tracker = rt.RankTracker(self.API_KEY, timeout=0.05)
            row = tracker.check("slow keyword", "example.com")

        self.assertEqual(row["status"], "error")
        self.assertEqual(row["error_type"], "timeout")
        self.assertIsNone(row["http_status"])
        self.assertIn("timed out", row["error_message"])

    def test_network_error_is_classified(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        with mock.patch.object(rt, "API_BASE_URL", f"http://127.0.0.1:{port}"):
            tracker = rt.RankTracker(self.API_KEY, timeout=0.5)
            row = tracker.check("offline", "example.com")

        self.assertEqual(row["status"], "error")
        self.assertEqual(row["error_type"], "network_error")
        self.assertIn("Could not reach Serqo API", row["error_message"])

    def test_parse_errors_are_classified(self) -> None:
        with MockSerpServer() as server:
            server.enqueue("bad json", raw="<html>not json</html>")
            server.enqueue("bad envelope", body={"success": False, "error": {"code": "BAD", "message": "nope"}})
            server.enqueue("bad results", body={"success": True, "data": {"results": "not-a-list"}})
            server.enqueue(
                "missing position",
                body=envelope([{"type": "organic", "title": "No rank", "url": "https://example.com/"}]),
            )
            tracker = rt.RankTracker(self.API_KEY, timeout=2)

            cases = [
                ("bad json", "not valid JSON"),
                ("bad envelope", "BAD: nope"),
                ("bad results", "data.results is not a list"),
                ("missing position", "valid integer position"),
            ]
            for keyword, expected in cases:
                with self.subTest(keyword=keyword):
                    row = tracker.check(keyword, "example.com")
                    self.assertEqual(row["status"], "error")
                    self.assertEqual(row["error_type"], "parse_error")
                    self.assertIn(expected, row["error_message"])
                    self.assertIsNone(row["rank"])


class ConfigAndCliTests(RankTrackerTestCase):
    def test_missing_api_key_raises_config_error(self) -> None:
        with self.assertRaises(rt.ConfigError):
            rt.RankTracker("   ")
        with self.assertRaises(rt.ConfigError):
            rt.load_api_key({"SERQO_API_KEY": "  ", "SERP_API_KEY": ""})

    def test_api_key_precedence_and_fallback(self) -> None:
        self.assertEqual(
            rt.load_api_key({"SERQO_API_KEY": "primary", "SERP_API_KEY": "fallback"}),
            "primary",
        )
        self.assertEqual(rt.load_api_key({"SERP_API_KEY": "fallback"}), "fallback")

    def test_invalid_options_rejected(self) -> None:
        with self.assertRaises(rt.ConfigError):
            rt.validate_options("USA", "en", 0, 1)
        with self.assertRaises(rt.ConfigError):
            rt.validate_options("us", "", 0, 1)
        with self.assertRaises(rt.ConfigError):
            rt.validate_options("us", "en", -1, 1)
        with self.assertRaises(rt.ConfigError):
            rt.validate_options("us", "en", 1_000_001, 1)
        with self.assertRaises(rt.ConfigError):
            rt.validate_options("us", "en", 0, 0)

    def test_cli_missing_key_exits_2_without_network_call(self) -> None:
        with MockSerpServer() as server:
            with tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "ranks.csv"
                stdout, stderr = io.StringIO(), io.StringIO()
                env = {"SERQO_API_KEY": "", "SERP_API_KEY": ""}
                with mock.patch.dict(os.environ, env, clear=False):
                    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                        code = rt.main(
                            [
                                "--keyword",
                                "anything",
                                "--domain",
                                "example.com",
                                "--output",
                                str(output),
                            ]
                        )
                self.assertEqual(code, 2)
                self.assertIn("SERQO_API_KEY", stderr.getvalue())
                self.assertFalse(output.exists())
                self.assertEqual(len(server.requests), 0)

    def test_cli_help_exits_zero(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as raised:
                rt.main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        help_text = stdout.getvalue()
        for expected in ("--keyword", "--keywords-file", "--domain", "--gl", "--hl", "--pages", "--output"):
            self.assertIn(expected, help_text)
        self.assertNotIn("--base-url", help_text)

    def test_default_api_origin_is_fixed(self) -> None:
        self.assertEqual(rt.API_BASE_URL, "https://api.serqo.io")
        with self.assertRaises(TypeError):
            rt.RankTracker(self.API_KEY, base_url="http://127.0.0.1:1")

    def test_cli_rejects_base_url_flag_as_unknown_argument(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                rt.main(
                    [
                        "--keyword",
                        "k",
                        "--domain",
                        "example.com",
                        "--base-url",
                        "http://127.0.0.1:1",
                    ]
                )
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("unrecognized arguments: --base-url", stderr.getvalue())

    def test_env_base_url_cannot_change_endpoint(self) -> None:
        with MockSerpServer() as server:
            server.enqueue("env ignored", body=envelope([result(1, "https://example.com/")]))
            stdout, stderr = io.StringIO(), io.StringIO()
            env = {
                "SERQO_API_KEY": self.API_KEY,
                "SERP_API_KEY": "",
                "SERQO_API_BASE_URL": "http://127.0.0.1:1",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = rt.main(
                        [
                            "--keyword",
                            "env ignored",
                            "--domain",
                            "example.com",
                            "--timeout",
                            "2",
                        ]
                    )
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(len(server.requests), 1)
        rows = list(csv.DictReader(io.StringIO(stdout.getvalue())))
        self.assertEqual(rows[0]["status"], "found")

    def test_cli_batch_from_file_to_csv(self) -> None:
        with MockSerpServer() as server:
            server.enqueue(
                "keyword one",
                body=envelope([result(3, "https://www.example.com/one", "One")]),
            )
            server.enqueue(
                "keyword two",
                body=envelope([result(1, "https://other.test/")], has_next=False, next_start=None),
            )
            server.enqueue(
                "keyword three",
                status=429,
                body={
                    "success": False,
                    "error": {
                        "code": "QUOTA_EXCEEDED",
                        "message": "Too many requests",
                        "retryable": True,
                        "retryAfterMs": 5000,
                    },
                },
            )
            with tempfile.TemporaryDirectory() as tmp:
                keyword_file = Path(tmp) / "keywords.txt"
                keyword_file.write_text(
                    "\ufeff# comment line\n\nkeyword one\nkeyword two\nkeyword one\nkeyword three\n",
                    encoding="utf-8",
                )
                output = Path(tmp) / "out" / "ranks.csv"
                stdout, stderr = io.StringIO(), io.StringIO()
                env = {"SERP_API_KEY": self.API_KEY, "SERQO_API_KEY": ""}
                with mock.patch.dict(os.environ, env, clear=False):
                    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                        code = rt.main(
                            [
                                "--keyword",
                                "keyword three",
                                "--keywords-file",
                                str(keyword_file),
                                "--domain",
                                "example.com",
                                "--gl",
                                "us",
                                "--hl",
                                "en",
                                "--output",
                                str(output),
                            ]
                        )

                self.assertEqual(code, 1)
                self.assertTrue(output.exists())
                csv_text = output.read_text(encoding="utf-8")
                self.assertNotIn(self.API_KEY, csv_text)
                self.assertNotIn(self.API_KEY, stderr.getvalue())
                rows = list(csv.DictReader(io.StringIO(csv_text)))
                self.assertEqual(list(rows[0].keys()), list(rt.CSV_COLUMNS))
                # Deduplicated and ordered: argument keyword three first, then file order.
                self.assertEqual(
                    [row["keyword"] for row in rows],
                    ["keyword three", "keyword one", "keyword two"],
                )
                by_keyword = {row["keyword"]: row for row in rows}

                found = by_keyword["keyword one"]
                self.assertEqual(found["status"], "found")
                self.assertEqual(found["rank"], "3")
                self.assertEqual(found["matched_url"], "https://www.example.com/one")
                self.assertEqual(found["domain"], "example.com")
                self.assertEqual(found["gl"], "us")
                self.assertEqual(found["hl"], "en")

                missing = by_keyword["keyword two"]
                self.assertEqual(missing["status"], "not_found")
                self.assertEqual(missing["rank"], "")
                self.assertEqual(missing["error_type"], "")

                failed = by_keyword["keyword three"]
                self.assertEqual(failed["status"], "error")
                self.assertEqual(failed["error_type"], "http_error")
                self.assertEqual(failed["http_status"], "429")
                self.assertIn("QUOTA_EXCEEDED", failed["error_message"])
                self.assertIn("retry after 5000 ms", failed["error_message"])
                self.assertIn("1 error(s)", stderr.getvalue())

    def test_cli_writes_csv_to_stdout_and_stderr_summary(self) -> None:
        with MockSerpServer() as server:
            server.enqueue("stdout keyword", body=envelope([result(1, "https://example.com/")]))
            stdout, stderr = io.StringIO(), io.StringIO()
            env = {"SERQO_API_KEY": self.API_KEY, "SERP_API_KEY": ""}
            with mock.patch.dict(os.environ, env, clear=False):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = rt.main(
                        [
                            "--keyword",
                            "stdout keyword",
                            "--domain",
                            "example.com",
                            "--timeout",
                            "2",
                        ]
                    )

        self.assertEqual(code, 0)
        rows = list(csv.DictReader(io.StringIO(stdout.getvalue())))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "found")
        self.assertIn("1 found, 0 not found, 0 error(s)", stderr.getvalue())

    def test_cli_invalid_config_returns_2_without_network(self) -> None:
        cases = [
            ["--keyword", "k", "--domain", "example.com", "--gl", "USA"],
            ["--keyword", "k", "--domain", "example.com", "--pages", "0"],
            ["--keyword", "k", "--domain", "example.com", "--start", "1000001"],
            ["--domain", "example.com"],
            ["--keyword", "k", "--keywords-file", "/nonexistent/keywords.txt", "--domain", "example.com"],
        ]
        with MockSerpServer() as server:
            env = {"SERQO_API_KEY": self.API_KEY, "SERP_API_KEY": ""}
            for args in cases:
                with self.subTest(args=args):
                    stderr = io.StringIO()
                    with mock.patch.dict(os.environ, env, clear=False):
                        with contextlib.redirect_stderr(stderr):
                            code = rt.main(args)
                    self.assertEqual(code, 2)
                    self.assertTrue(stderr.getvalue().strip())
            self.assertEqual(len(server.requests), 0)


if __name__ == "__main__":
    unittest.main()
