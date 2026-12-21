"""Command-line entry point for the AI web search agent.

Usage::

    python3 -m ai_search_agent [options] [question words ...]

With no question arguments, one line is read from stdin (single-turn
interactive mode). Errors go to stderr with a category label and exit code;
all secrets are redacted before output.
"""

from __future__ import annotations

import argparse
import sys
from typing import Sequence, TextIO
from urllib.request import OpenerDirector

from .agent import MAX_ALLOWED_RESULTS, MIN_SNIPPET_CHARS, RunOptions, run_agent
from .config import load_config
from .errors import AgentError, EXIT_CONFIG, redact_secrets
from .results import DEFAULT_MAX_RESULTS, DEFAULT_MAX_SNIPPET_CHARS


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser (kept separate for tests)."""
    parser = argparse.ArgumentParser(
        prog="python3 -m ai_search_agent",
        description=(
            "Ask a question using Serqo Google web results and an optional "
            "OpenAI-compatible LLM."
        ),
    )
    parser.add_argument(
        "question",
        nargs="*",
        help="Question to answer. If omitted, read one line from stdin.",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help=(
            "Do not call an LLM; print a local extractive summary of the "
            "search results (not an LLM answer)."
        ),
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=DEFAULT_MAX_RESULTS,
        help=(
            f"Number of top results to use, 1-{MAX_ALLOWED_RESULTS} "
            f"(default {DEFAULT_MAX_RESULTS})."
        ),
    )
    parser.add_argument(
        "--max-snippet-chars",
        type=int,
        default=DEFAULT_MAX_SNIPPET_CHARS,
        help=(
            "Maximum snippet characters kept per result "
            f"(default {DEFAULT_MAX_SNIPPET_CHARS})."
        ),
    )
    parser.add_argument(
        "--gl",
        default="us",
        help="Two-letter Serqo search market country code (default: us).",
    )
    parser.add_argument(
        "--hl",
        default="en",
        help="Serqo interface language code (default: en).",
    )
    return parser


def _read_question(
    args: argparse.Namespace,
    *,
    stdin: TextIO,
    stdout: TextIO,
) -> str:
    """Return the question from arguments, or read one line interactively."""
    question = " ".join(args.question).strip()
    if question:
        return question
    if stdin.isatty():
        stdout.write("Question: ")
        stdout.flush()
    line = stdin.readline()
    return line.strip() if line else ""


def main(
    argv: Sequence[str] | None = None,
    *,
    environ=None,
    opener: OpenerDirector | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run the CLI and return a documented process exit code."""
    stdin_stream = stdin or sys.stdin
    stdout_stream = stdout or sys.stdout
    stderr_stream = stderr or sys.stderr

    parser = build_parser()
    args = parser.parse_args(argv)

    # --- Validate options before reading input or calling any API. ---
    if not (len(args.gl) == 2 and args.gl.isascii() and args.gl.isalpha() and args.gl.islower()):
        parser.error("--gl must be a two-letter lowercase country code, for example us.")
    if not args.hl.strip():
        parser.error("--hl must not be empty.")
    if not 1 <= args.max_results <= MAX_ALLOWED_RESULTS:
        parser.error(f"--max-results must be between 1 and {MAX_ALLOWED_RESULTS}.")
    if args.max_snippet_chars < MIN_SNIPPET_CHARS:
        parser.error(f"--max-snippet-chars must be at least {MIN_SNIPPET_CHARS}.")

    question = _read_question(args, stdin=stdin_stream, stdout=stdout_stream)
    if not question:
        stderr_stream.write(
            "Error: no question provided. Pass it as an argument or type one "
            "line on stdin.\n"
        )
        return EXIT_CONFIG

    secrets: list[str] = []
    try:
        config = load_config(environ)
        secrets = [config.serqo_api_key, config.llm_api_key]
        options = RunOptions(
            no_llm=args.no_llm,
            max_results=args.max_results,
            max_snippet_chars=args.max_snippet_chars,
            gl=args.gl,
            hl=args.hl,
        )
        result = run_agent(question, config, options, opener=opener)
    except AgentError as error:
        message = redact_secrets(error.message, secrets)
        stderr_stream.write(f"Error [{error.category}]: {message}\n")
        return error.exit_code
    except KeyboardInterrupt:
        stderr_stream.write("\nInterrupted.\n")
        return 130
    except Exception as error:  # noqa: BLE001 - last-resort guard for CLI output
        message = redact_secrets(str(error), secrets)
        stderr_stream.write(
            f"Error [unexpected] ({type(error).__name__}): {message}\n"
        )
        return 1

    stdout_stream.write(result.render())
    return 0
