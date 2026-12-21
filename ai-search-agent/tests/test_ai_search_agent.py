"""Offline tests for the AI search agent example.

Every HTTP call goes to an ephemeral local ``ThreadingHTTPServer`` mock; no
test touches the real Serqo API, a real LLM endpoint, or any external network.
Coverage includes the Serqo request/response contract, result trimming, prompt
construction, citation mapping, local fallback mode, classified timeout/HTTP/
format/empty-result failures, configuration precedence, and CLI behavior.
"""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import threading
import time
import unittest
from dataclasses import dataclass
from typing import Any, Callable
from urllib.request import ProxyHandler, build_opener

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai_search_agent import serqo_client
from ai_search_agent.agent import RunOptions, run_agent
from ai_search_agent.cli import main
from ai_search_agent.config import load_config
from ai_search_agent.errors import (
    ConfigError,
    EmptyResultsError,
    LLMError,
    LLMHttpError,
    LLMResponseError,
    LLMTimeoutError,
    SearchError,
    SearchHttpError,
    SearchResponseError,
    SearchTimeoutError,
    redact_secrets,
)
from ai_search_agent.http_client import TransportResponseError, post_json
from ai_search_agent.llm_client import ChatCompletionClient, build_chat_endpoint
from ai_search_agent.prompt import build_messages, extract_citations
from ai_search_agent.results import SearchResult, trim_results
from ai_search_agent.serqo_client import SerqoClient, build_search_endpoint

SERQO_KEY = "serqo-secret-key"
LLM_KEY = "llm-secret-key"


# ---------------------------------------------------------------------------
# Local mock HTTP server
# ---------------------------------------------------------------------------


@dataclass
class MockResponse:
    """A canned HTTP response; ``delay`` simulates a slow upstream."""

    status: int = 200
    body: object = None
    content_type: str = "application/json"
    delay: float = 0.0

    def encoded(self) -> bytes:
        if isinstance(self.body, bytes):
            return self.body
        if isinstance(self.body, str):
            return self.body.encode("utf-8")
        return json.dumps(self.body).encode("utf-8")


@dataclass
class RequestRecord:
    path: str
    method: str
    headers: dict[str, str]
    body: Any


def json_response(payload: object, *, status: int = 200, delay: float = 0.0) -> MockResponse:
    """Build a JSON mock response."""
    return MockResponse(status=status, body=payload, delay=delay)


class MockHTTPServer:
    """Threaded local HTTP server with route handlers and request recording."""

    def __init__(self):
        self.requests: list[RequestRecord] = []
        self.routes: dict[str, Callable[[RequestRecord], MockResponse]] = {}
        self._stopped = False
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - stdlib naming
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    parsed_body = json.loads(raw.decode("utf-8")) if raw else None
                except (UnicodeDecodeError, json.JSONDecodeError):
                    parsed_body = None
                record = RequestRecord(
                    path=self.path,
                    method="POST",
                    headers={key.lower(): value for key, value in self.headers.items()},
                    body=parsed_body,
                )
                outer.requests.append(record)

                route = outer.routes.get(self.path)
                if route is None:
                    response = json_response(
                        {"error": {"message": f"no mock route for {self.path}"}},
                        status=404,
                    )
                else:
                    response = route(record)

                if response.delay:
                    time.sleep(response.delay)
                payload = response.encoded()
                try:
                    self.send_response(response.status)
                    self.send_header("Content-Type", response.content_type)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    # Expected when the client already timed out.
                    pass

            def log_message(self, format, *args):  # noqa: A002 - stdlib signature
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )

    def start(self) -> "MockHTTPServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def requests_for(self, path: str) -> list[RequestRecord]:
        return [record for record in self.requests if record.path == path]


def local_opener():
    """Return a urllib opener that ignores any proxy environment variables."""
    return build_opener(ProxyHandler({}))


# ---------------------------------------------------------------------------
# Fixture payload helpers
# ---------------------------------------------------------------------------


def make_envelope(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a Serqo search success envelope matching the public contract."""
    return {
        "success": True,
        "requestId": "req_test",
        "data": {
            "engine": "google",
            "type": "web",
            "query": {"q": "fixture", "gl": "us", "hl": "en"},
            "searchInformation": {"totalResults": len(results), "timeTakenSeconds": 0.1},
            "results": results,
            "features": {},
            "pagination": {
                "page": 1,
                "start": 0,
                "hasNext": False,
                "nextStart": None,
                "nextCursor": None,
            },
            "meta": {"elapsedMs": 100},
        },
        "meta": {"cache": "miss"},
    }


def make_llm_response(content: Any) -> dict[str, Any]:
    """Build an OpenAI-compatible chat completion response."""
    return {
        "id": "chatcmpl_test",
        "object": "chat.completion",
        "model": "test-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


RAW_RESULTS: list[dict[str, Any]] = [
    {
        "position": 1,
        "type": "organic",
        "title": "  First   result\n",
        "url": "https://example.com/one",
        "snippet": "This snippet has\nnewlines and is long enough to trim",
        "extra": "should-not-appear",
    },
    {
        "position": 2,
        "type": "organic",
        "title": "Duplicate",
        "url": "https://example.com/one",
        "snippet": "duplicate url",
    },
    {
        "position": 3,
        "type": "organic",
        "title": "No title result",
        "url": "https://example.com/no-title",
        "snippet": "no title",
    },
    {
        "position": 4,
        "type": "organic",
        "title": "Missing url",
        "snippet": "skip me",
    },
    {
        "position": 5,
        "type": "organic",
        "title": "Bad scheme",
        "url": "javascript:alert(1)",
        "snippet": "skip me too",
    },
    {
        "position": 6,
        "type": "organic",
        "title": "Third result",
        "url": "https://example.com/three",
        "snippet": "short snippet",
    },
]


def base_env(server: MockHTTPServer, **overrides: str) -> dict[str, str]:
    """Environment mapping for a full LLM-enabled run against the mock server."""
    env = {
        "SERQO_API_KEY": SERQO_KEY,
        "SERQO_TIMEOUT": "2",
        "LLM_BASE_URL": server.base_url + "/v1",
        "LLM_API_KEY": LLM_KEY,
        "LLM_MODEL": "test-model",
        "LLM_TIMEOUT": "2",
    }
    env.update(overrides)
    return env


def search_only_env(server: MockHTTPServer, **overrides: str) -> dict[str, str]:
    """Environment mapping for local ``--no-llm`` runs."""
    env = {
        "SERQO_API_KEY": SERQO_KEY,
        "SERQO_TIMEOUT": "2",
    }
    env.update(overrides)
    return env


class ServerTestCase(unittest.TestCase):
    """Base class that starts a fresh mock server per test."""

    def setUp(self):
        self.server = MockHTTPServer().start()
        self.addCleanup(self.server.stop)
        # The Serqo API origin is fixed in production code; tests point the
        # module-level constant at the local mock server in-process.
        origin_patch = mock.patch.object(
            serqo_client, "DEFAULT_BASE_URL", self.server.base_url
        )
        origin_patch.start()
        self.addCleanup(origin_patch.stop)
        self.opener = local_opener()

    def default_routes(self, *, llm_answer: str = "Answer cites [1] and [3]. Ghost [9]."):
        self.server.routes["/v1/search"] = lambda record: json_response(make_envelope(RAW_RESULTS))
        self.server.routes["/v1/chat/completions"] = lambda record: json_response(
            make_llm_response(llm_answer)
        )


# ---------------------------------------------------------------------------
# Unit tests: trimming, endpoints, citations, config
# ---------------------------------------------------------------------------


class TrimAndPromptTests(unittest.TestCase):
    def test_trim_keeps_only_title_url_snippet_and_caps_length(self):
        results = trim_results(make_envelope(RAW_RESULTS), max_results=3, max_snippet_chars=25)
        self.assertEqual(
            [result.url for result in results],
            [
                "https://example.com/one",
                "https://example.com/no-title",
                "https://example.com/three",
            ],
        )
        first = results[0]
        self.assertEqual(first.title, "First result")
        self.assertEqual(first.position, 1)
        self.assertLessEqual(len(first.snippet), 25)
        self.assertTrue(first.snippet.endswith("..."))
        self.assertNotIn("\n", first.snippet)
        self.assertFalse(hasattr(first, "extra"))
        self.assertEqual(results[1].title, "No title result")
        self.assertEqual(results[1].snippet, "no title")
        self.assertEqual(results[2].position, 6)

    def test_trim_raises_for_empty_results(self):
        with self.assertRaises(EmptyResultsError):
            trim_results(make_envelope([]))

    def test_trim_raises_when_no_result_has_usable_url(self):
        payload = [
            {"position": 1, "title": "FTP", "url": "ftp://example.com/a", "snippet": "x"},
            {"position": 2, "title": "Missing", "snippet": "x"},
        ]
        with self.assertRaises(EmptyResultsError) as ctx:
            trim_results(make_envelope(payload))
        self.assertIn("usable http(s) URL", str(ctx.exception))

    def test_trim_raises_for_invalid_results_shape(self):
        with self.assertRaises(SearchResponseError):
            trim_results({"data": {"results": "nope"}})
        with self.assertRaises(SearchResponseError):
            trim_results({"data": None})

    def test_build_messages_numbers_results_and_marks_missing_fields(self):
        results = [
            SearchResult(position=1, title="", url="https://example.com/a", snippet=""),
            SearchResult(position=2, title="Title B", url="https://example.com/b", snippet="Snip B"),
        ]
        messages = build_messages("What is X?", results)
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        self.assertIn("untrusted", messages[0]["content"].lower())
        self.assertIn("[1]", messages[0]["content"])
        user = messages[1]["content"]
        self.assertIn("Question: What is X?", user)
        self.assertIn("[1] Title: (no title returned)", user)
        self.assertIn("URL: https://example.com/a", user)
        self.assertIn("Snippet: (no snippet returned)", user)
        self.assertIn("[2] Title: Title B", user)
        self.assertIn("Snippet: Snip B", user)

    def test_extract_citations_maps_order_and_invalid_indices(self):
        report = extract_citations("Alpha [2]. Beta [1, 2]. Ghost [9].", 3)
        self.assertEqual(report.cited_indices, [2, 1])
        self.assertEqual(report.invalid_indices, [9])

    def test_extract_citations_handles_no_markers(self):
        report = extract_citations("No citation markers here.", 3)
        self.assertEqual(report.cited_indices, [])
        self.assertEqual(report.invalid_indices, [])

    def test_endpoint_builders(self):
        self.assertEqual(build_search_endpoint("https://api.serqo.io"), "https://api.serqo.io/v1/search")
        self.assertEqual(build_search_endpoint("https://api.serqo.io/"), "https://api.serqo.io/v1/search")
        self.assertEqual(build_search_endpoint("https://api.serqo.io/v1"), "https://api.serqo.io/v1/search")
        self.assertEqual(
            build_chat_endpoint("https://llm.example/v1"),
            "https://llm.example/v1/chat/completions",
        )
        self.assertEqual(
            build_chat_endpoint("https://llm.example/v1/chat/completions"),
            "https://llm.example/v1/chat/completions",
        )

    def test_redact_secrets_ignores_partial_overlap(self):
        text = "key=super-secret-key and prefix=super"
        redacted = redact_secrets(text, ["super", "super-secret-key", ""])
        self.assertNotIn("super-secret-key", redacted)
        self.assertNotIn("super", redacted)
        self.assertIn("***", redacted)


class ConfigTests(unittest.TestCase):
    def test_prefers_serqo_key_and_falls_back_to_serp_key(self):
        config = load_config({"SERQO_API_KEY": SERQO_KEY, "SERP_API_KEY": "fallback"})
        self.assertEqual(config.serqo_api_key, SERQO_KEY)
        self.assertFalse(hasattr(config, "serqo_base_url"))
        self.assertEqual(config.serqo_timeout, 15.0)
        self.assertFalse(config.llm_configured)

        fallback = load_config({"SERP_API_KEY": "fallback"})
        self.assertEqual(fallback.serqo_api_key, "fallback")

    def test_serqo_base_url_env_is_not_supported(self):
        self.assertEqual(serqo_client.DEFAULT_BASE_URL, "https://api.serqo.io")
        config = load_config(
            {
                "SERQO_API_KEY": SERQO_KEY,
                "SERQO_BASE_URL": "http://127.0.0.1:1",
            }
        )
        self.assertFalse(hasattr(config, "serqo_base_url"))
        with self.assertRaises(TypeError):
            SerqoClient(SERQO_KEY, base_url="http://127.0.0.1:1")

    def test_requires_search_key(self):
        with self.assertRaises(ConfigError) as ctx:
            load_config({})
        self.assertIn("SERQO_API_KEY", str(ctx.exception))
        with self.assertRaises(ConfigError):
            load_config({"SERQO_API_KEY": "   ", "SERP_API_KEY": ""})

    def test_rejects_invalid_timeouts_and_urls(self):
        with self.assertRaises(ConfigError) as ctx:
            load_config({"SERQO_API_KEY": SERQO_KEY, "SERQO_TIMEOUT": "abc"})
        self.assertIn("SERQO_TIMEOUT", str(ctx.exception))

        with self.assertRaises(ConfigError):
            load_config({"SERQO_API_KEY": SERQO_KEY, "LLM_TIMEOUT": "-1"})

        with self.assertRaises(ConfigError) as ctx:
            load_config({"SERQO_API_KEY": SERQO_KEY, "LLM_BASE_URL": "not a url"})
        self.assertIn("LLM_BASE_URL", str(ctx.exception))

    def test_missing_llm_fields_are_reported(self):
        config = load_config({"SERQO_API_KEY": SERQO_KEY, "LLM_MODEL": "m"})
        self.assertFalse(config.llm_configured)
        self.assertEqual(config.missing_llm_fields(), ["LLM_BASE_URL", "LLM_API_KEY"])


# ---------------------------------------------------------------------------
# Integration tests against local mock HTTP servers
# ---------------------------------------------------------------------------


class AgentFlowTests(ServerTestCase):
    def test_full_flow_contract_trimming_prompt_citations_and_redaction(self):
        self.default_routes()
        config = load_config(base_env(self.server))
        options = RunOptions(max_results=3, max_snippet_chars=25)

        result = run_agent(
            "test question",
            config,
            options,
            opener=self.opener,
        )

        # --- Serqo request contract. ---
        search_requests = self.server.requests_for("/v1/search")
        self.assertEqual(len(search_requests), 1)
        search_request = search_requests[0]
        self.assertEqual(search_request.method, "POST")
        self.assertEqual(search_request.headers.get("x-api-key"), SERQO_KEY)
        self.assertEqual(search_request.headers.get("content-type"), "application/json")
        self.assertEqual(
            search_request.body,
            {
                "q": "test question",
                "engine": "google",
                "type": "web",
                "gl": "us",
                "hl": "en",
            },
        )

        # --- LLM request contract and trimmed context. ---
        llm_requests = self.server.requests_for("/v1/chat/completions")
        self.assertEqual(len(llm_requests), 1)
        llm_request = llm_requests[0]
        self.assertEqual(llm_request.headers.get("authorization"), f"Bearer {LLM_KEY}")
        self.assertEqual(llm_request.headers.get("content-type"), "application/json")
        self.assertEqual(llm_request.body["model"], "test-model")
        messages = llm_request.body["messages"]
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        user_content = messages[1]["content"]
        self.assertIn("Question: test question", user_content)
        self.assertIn("[1] Title: First result", user_content)
        self.assertIn("URL: https://example.com/one", user_content)
        self.assertIn("[3] Title: Third result", user_content)
        self.assertIn("URL: https://example.com/three", user_content)
        self.assertNotIn("[4]", user_content)
        self.assertNotIn("should-not-appear", json.dumps(llm_request.body))
        self.assertNotIn("is long enough to trim", user_content)

        # --- Citation mapping and rendered sources. ---
        self.assertEqual(result.mode, "llm")
        self.assertEqual(result.cited_indices, [1, 3])
        self.assertTrue(any("[9]" in warning for warning in result.warnings))
        rendered = result.render()
        self.assertIn("Answer:", rendered)
        self.assertIn("Sources:", rendered)
        self.assertIn("[1] First result — https://example.com/one", rendered)
        self.assertIn("[3] Third result — https://example.com/three", rendered)
        self.assertNotIn("https://example.com/no-title", rendered)
        self.assertNotIn(SERQO_KEY, rendered)
        self.assertNotIn(LLM_KEY, rendered)

    def test_custom_search_options_are_forwarded(self):
        self.default_routes(llm_answer="Only [1] is used.")
        env = base_env(self.server)
        result = run_agent(
            "custom options",
            load_config(env),
            RunOptions(max_results=2, max_snippet_chars=30, gl="de", hl="de"),
            opener=self.opener,
        )
        search_body = self.server.requests_for("/v1/search")[0].body
        self.assertEqual(search_body["gl"], "de")
        self.assertEqual(search_body["hl"], "de")
        user_content = self.server.requests_for("/v1/chat/completions")[0].body["messages"][1]["content"]
        self.assertIn("[2]", user_content)
        self.assertNotIn("[3]", user_content)
        self.assertEqual(result.cited_indices, [1])
        self.assertNotIn("https://example.com/three", result.render())

    def test_no_llm_local_summary_is_labelled_and_skips_llm(self):
        self.server.routes["/v1/search"] = lambda record: json_response(make_envelope(RAW_RESULTS))
        config = load_config(search_only_env(self.server))

        result = run_agent(
            "local question",
            config,
            RunOptions(no_llm=True),
            opener=self.opener,
        )

        self.assertEqual(result.mode, "local")
        self.assertEqual(result.cited_indices, [1, 2, 3])
        rendered = result.render()
        self.assertIn("Answer (local extractive summary, not an LLM answer):", rendered)
        self.assertIn("Sources (all retrieved results):", rendered)
        self.assertIn("https://example.com/one", rendered)
        self.assertIn("https://example.com/no-title", rendered)
        self.assertIn("https://example.com/three", rendered)
        self.assertEqual(self.server.requests_for("/v1/chat/completions"), [])
        self.assertEqual(len(self.server.requests_for("/v1/search")), 1)

    def test_llm_answer_without_citations_warns_and_attributes_nothing(self):
        self.default_routes(llm_answer="An answer with no markers at all.")
        config = load_config(base_env(self.server))
        result = run_agent("uncited question", config, opener=self.opener)
        self.assertEqual(result.cited_indices, [])
        self.assertEqual(len(result.warnings), 1)
        self.assertIn("did not include any [n] citation markers", result.warnings[0])
        rendered = result.render()
        self.assertIn("(none — the model did not cite any of the numbered search results)", rendered)
        self.assertIn("Warnings:", rendered)
        self.assertNotIn("https://example.com/one", rendered)


class SearchErrorTests(ServerTestCase):
    def test_missing_search_key_stops_before_any_request(self):
        env = search_only_env(self.server)
        env.pop("SERQO_API_KEY")
        stdout, stderr = io.StringIO(), io.StringIO()
        code = main(
            ["--no-llm", "question"],
            environ=env,
            opener=self.opener,
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 2)
        self.assertIn("SERQO_API_KEY", stderr.getvalue())
        self.assertEqual(self.server.requests, [])

    def test_missing_llm_config_fails_before_paid_search(self):
        self.server.routes["/v1/search"] = lambda record: json_response(make_envelope(RAW_RESULTS))
        env = search_only_env(self.server)
        stdout, stderr = io.StringIO(), io.StringIO()
        code = main(
            ["question"],
            environ=env,
            opener=self.opener,
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 2)
        stderr_text = stderr.getvalue()
        self.assertIn("LLM_BASE_URL", stderr_text)
        self.assertIn("LLM_API_KEY", stderr_text)
        self.assertIn("LLM_MODEL", stderr_text)
        self.assertIn("--no-llm", stderr_text)
        self.assertEqual(self.server.requests, [])

    def test_search_http_error_envelope_fields(self):
        self.server.routes["/v1/search"] = lambda record: json_response(
            {
                "success": False,
                "requestId": "req_unauth",
                "error": {
                    "code": "UNAUTHORIZED",
                    "message": "Invalid API key",
                    "retryable": False,
                },
            },
            status=401,
        )
        config = load_config(search_only_env(self.server))
        with self.assertRaises(SearchHttpError) as ctx:
            run_agent("q", config, RunOptions(no_llm=True), opener=self.opener)
        error = ctx.exception
        self.assertEqual(error.status, 401)
        self.assertEqual(error.code, "UNAUTHORIZED")
        self.assertEqual(error.request_id, "req_unauth")
        self.assertIn("HTTP 401", error.message)
        self.assertIn("UNAUTHORIZED", error.message)
        self.assertIn("req_unauth", error.message)
        self.assertNotIn(SERQO_KEY, str(error))

    def test_search_429_retry_metadata(self):
        self.server.routes["/v1/search"] = lambda record: json_response(
            {
                "success": False,
                "requestId": "req_limit",
                "error": {
                    "code": "QUOTA_EXCEEDED",
                    "message": "Slow down",
                    "retryable": True,
                    "retryAfterMs": 1500,
                },
            },
            status=429,
        )
        with self.assertRaises(SearchHttpError) as ctx:
            run_agent(
                "q",
                load_config(search_only_env(self.server)),
                RunOptions(no_llm=True),
                opener=self.opener,
            )
        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(ctx.exception.retry_after_ms, 1500)
        self.assertIn("1500ms", ctx.exception.message)

    def test_search_timeout_is_classified(self):
        self.server.routes["/v1/search"] = lambda record: json_response(
            make_envelope(RAW_RESULTS), delay=0.4
        )
        env = search_only_env(self.server, SERQO_TIMEOUT="0.15")
        started = time.monotonic()
        with self.assertRaises(SearchTimeoutError) as ctx:
            run_agent(
                "slow query",
                load_config(env),
                RunOptions(no_llm=True),
                opener=self.opener,
            )
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(ctx.exception.category, "search_timeout")
        self.assertIn("timed out", ctx.exception.message)

    def test_search_invalid_json_and_non_object_json(self):
        self.server.routes["/v1/search"] = lambda record: MockResponse(
            status=200, body="<html>not json</html>", content_type="text/html"
        )
        with self.assertRaises(SearchResponseError):
            run_agent(
                "q",
                load_config(search_only_env(self.server)),
                RunOptions(no_llm=True),
                opener=self.opener,
            )

        self.server.routes["/v1/search"] = lambda record: json_response(["not", "an", "object"])
        with self.assertRaises(SearchResponseError):
            run_agent(
                "q",
                load_config(search_only_env(self.server)),
                RunOptions(no_llm=True),
                opener=self.opener,
            )

    def test_search_success_false_and_bad_results_shape(self):
        self.server.routes["/v1/search"] = lambda record: json_response(
            {"success": False, "error": {"code": "INVALID_PARAM", "message": "bad"}}
        )
        with self.assertRaises(SearchResponseError) as ctx:
            run_agent(
                "q",
                load_config(search_only_env(self.server)),
                RunOptions(no_llm=True),
                opener=self.opener,
            )
        self.assertIn("INVALID_PARAM", str(ctx.exception))

        self.server.routes["/v1/search"] = lambda record: json_response(
            {"success": True, "data": {"results": "not-a-list"}}
        )
        with self.assertRaises(SearchResponseError):
            run_agent(
                "q",
                load_config(search_only_env(self.server)),
                RunOptions(no_llm=True),
                opener=self.opener,
            )

    def test_empty_results_exit_code_and_no_llm_call(self):
        self.server.routes["/v1/search"] = lambda record: json_response(make_envelope([]))
        self.server.routes["/v1/chat/completions"] = lambda record: json_response(
            make_llm_response("should never be called")
        )
        stdout, stderr = io.StringIO(), io.StringIO()
        code = main(
            ["empty query"],
            environ=base_env(self.server),
            opener=self.opener,
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 4)
        self.assertIn("No search results were returned", stderr.getvalue())
        self.assertIn("[empty_results]", stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(self.server.requests_for("/v1/chat/completions"), [])

    def test_search_network_error_is_classified(self):
        dead = MockHTTPServer().start()
        dead_url = dead.base_url
        dead.stop()
        env = search_only_env(self.server, SERQO_TIMEOUT="0.5")
        with mock.patch.object(serqo_client, "DEFAULT_BASE_URL", dead_url):
            with self.assertRaises(SearchError) as ctx:
                run_agent(
                    "q",
                    load_config(env),
                    RunOptions(no_llm=True),
                    opener=self.opener,
                )
        self.assertNotIsInstance(ctx.exception, SearchTimeoutError)
        self.assertIn("Could not reach the Serqo API", ctx.exception.message)

    def test_cli_redacts_secret_echoed_in_api_error(self):
        self.server.routes["/v1/search"] = lambda record: json_response(
            {
                "success": False,
                "requestId": "req_echo",
                "error": {
                    "code": "UNAUTHORIZED",
                    "message": f"Rejected key {SERQO_KEY}",
                    "retryable": False,
                },
            },
            status=401,
        )
        stdout, stderr = io.StringIO(), io.StringIO()
        code = main(
            ["--no-llm", "question"],
            environ=search_only_env(self.server),
            opener=self.opener,
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 3)
        self.assertNotIn(SERQO_KEY, stderr.getvalue())
        self.assertIn("***", stderr.getvalue())
        self.assertIn("[search_http]", stderr.getvalue())


class LLMErrorTests(ServerTestCase):
    def setUp(self):
        super().setUp()
        self.server.routes["/v1/search"] = lambda record: json_response(make_envelope(RAW_RESULTS))

    def test_llm_http_error_and_secret_redaction(self):
        self.server.routes["/v1/chat/completions"] = lambda record: json_response(
            {
                "error": {
                    "message": f"Upstream overloaded; echoed {LLM_KEY}",
                    "type": "server_error",
                    "code": "overloaded",
                }
            },
            status=500,
        )
        stdout, stderr = io.StringIO(), io.StringIO()
        code = main(
            ["question"],
            environ=base_env(self.server),
            opener=self.opener,
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 5)
        stderr_text = stderr.getvalue()
        self.assertIn("[llm_http]", stderr_text)
        self.assertIn("HTTP 500", stderr_text)
        self.assertIn("overloaded", stderr_text)
        self.assertNotIn(LLM_KEY, stderr_text)
        self.assertIn("***", stderr_text)
        self.assertEqual(stdout.getvalue(), "")

    def test_llm_error_objects_expose_status_and_code(self):
        self.server.routes["/v1/chat/completions"] = lambda record: json_response(
            {"error": {"message": "bad request", "type": "invalid_request_error"}},
            status=400,
        )
        with self.assertRaises(LLMHttpError) as ctx:
            run_agent(
                "q",
                load_config(base_env(self.server)),
                opener=self.opener,
            )
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(ctx.exception.code, "invalid_request_error")

    def test_llm_timeout_is_classified(self):
        self.server.routes["/v1/chat/completions"] = lambda record: json_response(
            make_llm_response("late"), delay=0.4
        )
        env = base_env(self.server, LLM_TIMEOUT="0.15")
        with self.assertRaises(LLMTimeoutError) as ctx:
            run_agent("q", load_config(env), opener=self.opener)
        self.assertEqual(ctx.exception.category, "llm_timeout")
        self.assertIn("timed out", ctx.exception.message)

    def test_llm_network_error_is_classified(self):
        dead = MockHTTPServer().start()
        dead_url = dead.base_url
        dead.stop()
        env = base_env(self.server, LLM_BASE_URL=dead_url + "/v1", LLM_TIMEOUT="0.5")
        with self.assertRaises(LLMError) as ctx:
            run_agent("q", load_config(env), opener=self.opener)
        self.assertNotIsInstance(ctx.exception, LLMTimeoutError)
        self.assertIn("Could not reach the LLM endpoint", ctx.exception.message)

    def test_llm_invalid_response_shapes(self):
        client = ChatCompletionClient(
            base_url=self.server.base_url + "/v1",
            api_key=LLM_KEY,
            model="test-model",
            timeout=1,
            opener=self.opener,
        )
        cases: list[MockResponse] = [
            json_response({"choices": []}),
            json_response({"choices": [{}]}),
            json_response({"choices": [{"message": {"content": "   "}}]}),
            MockResponse(status=200, body="not json", content_type="text/plain"),
        ]
        for response in cases:
            with self.subTest(body=response.body):
                self.server.routes["/v1/chat/completions"] = lambda record, r=response: r
                with self.assertRaises(LLMResponseError):
                    client.complete([{"role": "user", "content": "hi"}])

    def test_llm_content_parts_are_supported(self):
        self.server.routes["/v1/chat/completions"] = lambda record: json_response(
            make_llm_response([{"type": "text", "text": "Part one "}, {"type": "text", "text": "[1]"}])
        )
        client = ChatCompletionClient(
            base_url=self.server.base_url + "/v1",
            api_key=LLM_KEY,
            model="test-model",
            timeout=1,
            opener=self.opener,
        )
        self.assertEqual(client.complete([{"role": "user", "content": "hi"}]), "Part one [1]")

    def test_uncited_llm_answer_exits_zero_with_warning(self):
        self.server.routes["/v1/chat/completions"] = lambda record: json_response(
            make_llm_response("No citation markers supplied.")
        )
        stdout, stderr = io.StringIO(), io.StringIO()
        code = main(
            ["question"],
            environ=base_env(self.server),
            opener=self.opener,
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 0)
        output = stdout.getvalue()
        self.assertIn("No citation markers supplied.", output)
        self.assertIn("(none — the model did not cite any of the numbered search results)", output)
        self.assertIn("did not include any [n] citation markers", output)


class CliTests(ServerTestCase):
    def setUp(self):
        super().setUp()
        self.default_routes()

    def test_one_shot_question_with_llm(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        code = main(
            ["what", "is", "serqo", "--max-results", "2"],
            environ=base_env(self.server),
            opener=self.opener,
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(self.server.requests_for("/v1/search")[0].body["q"], "what is serqo")
        self.assertEqual(self.server.requests_for("/v1/search")[0].body["gl"], "us")
        output = stdout.getvalue()
        self.assertIn("Answer:", output)
        self.assertIn("Answer cites [1] and [3].", output)
        self.assertIn("Sources:", output)
        self.assertIn("[1] First result — https://example.com/one", output)
        self.assertNotIn(SERQO_KEY, output)
        self.assertNotIn(LLM_KEY, output)
        self.assertEqual(stderr.getvalue(), "")

    def test_interactive_single_turn_local_mode(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        code = main(
            ["--no-llm"],
            environ=search_only_env(self.server),
            opener=self.opener,
            stdin=io.StringIO("interactive question\n"),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(
            self.server.requests_for("/v1/search")[0].body["q"],
            "interactive question",
        )
        self.assertEqual(self.server.requests_for("/v1/chat/completions"), [])
        output = stdout.getvalue()
        self.assertTrue(
            output.startswith("Answer (local extractive summary, not an LLM answer):")
        )
        self.assertIn("interactive question", output)

    def test_interactive_eof_and_blank_line_return_config_error(self):
        for stdin_text in ("", "\n", "   \n"):
            with self.subTest(stdin=repr(stdin_text)):
                stdout, stderr = io.StringIO(), io.StringIO()
                code = main(
                    ["--no-llm"],
                    environ=search_only_env(self.server),
                    opener=self.opener,
                    stdin=io.StringIO(stdin_text),
                    stdout=stdout,
                    stderr=stderr,
                )
                self.assertEqual(code, 2)
                self.assertIn("no question provided", stderr.getvalue())
                self.assertEqual(self.server.requests, [])

    def test_invalid_options_are_rejected_before_requests(self):
        cases = [
            ["--no-llm", "--max-results", "0", "q"],
            ["--no-llm", "--max-results", "11", "q"],
            ["--no-llm", "--max-snippet-chars", "5", "q"],
            ["--no-llm", "--gl", "USA", "q"],
            ["--no-llm", "--gl", "US", "q"],
            ["--no-llm", "--hl", " ", "q"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as ctx:
                        main(
                            argv,
                            environ=search_only_env(self.server),
                            opener=self.opener,
                            stdin=io.StringIO(),
                            stdout=io.StringIO(),
                            stderr=io.StringIO(),
                        )
                self.assertEqual(ctx.exception.code, 2)
                self.assertEqual(self.server.requests, [])

    def test_cli_search_options_forwarded_in_local_mode(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        code = main(
            [
                "--no-llm",
                "--max-results",
                "2",
                "--max-snippet-chars",
                "25",
                "--gl",
                "de",
                "--hl",
                "de",
                "local options question",
            ],
            environ=search_only_env(self.server),
            opener=self.opener,
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 0, stderr.getvalue())
        body = self.server.requests_for("/v1/search")[0].body
        self.assertEqual(body["q"], "local options question")
        self.assertEqual(body["gl"], "de")
        self.assertEqual(body["hl"], "de")
        self.assertEqual(self.server.requests_for("/v1/chat/completions"), [])
        output = stdout.getvalue()
        self.assertIn("Answer (local extractive summary, not an LLM answer):", output)
        self.assertIn("https://example.com/one", output)
        self.assertIn("https://example.com/no-title", output)
        self.assertNotIn("https://example.com/three", output)

    def test_serqo_base_url_env_cannot_redirect_requests(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        env = search_only_env(self.server, SERQO_BASE_URL="http://127.0.0.1:1")
        code = main(
            ["--no-llm", "fixed endpoint question"],
            environ=env,
            opener=self.opener,
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(len(self.server.requests_for("/v1/search")), 1)
        self.assertIn("fixed endpoint question", stdout.getvalue())


class HttpClientTests(unittest.TestCase):
    def test_post_json_returns_transport_response_error_for_oversized_body(self):
        server = MockHTTPServer().start()
        self.addCleanup(server.stop)
        server.routes["/big"] = lambda record: json_response({"blob": "x" * 500})

        from ai_search_agent import http_client

        original_limit = http_client.MAX_RESPONSE_BYTES
        http_client.MAX_RESPONSE_BYTES = 50
        self.addCleanup(setattr, http_client, "MAX_RESPONSE_BYTES", original_limit)

        with self.assertRaises(TransportResponseError):
            post_json(
                server.base_url + "/big",
                {},
                {},
                1,
                opener=local_opener(),
            )


if __name__ == "__main__":
    unittest.main()
