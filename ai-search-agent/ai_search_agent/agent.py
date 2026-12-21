"""End-to-end orchestration: question -> Serqo search -> trimmed context -> answer.

Configuration and output safety rules:
- LLM mode validates that the LLM is configured *before* issuing a paid search
  request, so a misconfigured run does not consume search credits.
- ``--no-llm`` returns a local extractive summary that is explicitly labelled
  as not an LLM answer, with no LLM call.
- No code here fetches full web pages or fabricates fields missing from Serqo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.request import OpenerDirector

from .config import Config
from .errors import ConfigError, UsageError
from .llm_client import ChatCompletionClient
from .prompt import build_local_summary, build_messages, extract_citations
from .results import (
    DEFAULT_MAX_RESULTS,
    DEFAULT_MAX_SNIPPET_CHARS,
    SearchResult,
    trim_results,
)
from .serqo_client import SerqoClient

MAX_ALLOWED_RESULTS = 10
MIN_SNIPPET_CHARS = 20


@dataclass(frozen=True)
class RunOptions:
    """Per-invocation options that are not secrets."""

    no_llm: bool = False
    max_results: int = DEFAULT_MAX_RESULTS
    max_snippet_chars: int = DEFAULT_MAX_SNIPPET_CHARS
    gl: str = "us"
    hl: str = "en"


@dataclass
class AgentResult:
    """Rendered-ready result of one question."""

    question: str
    mode: str  # "llm" or "local"
    results: list[SearchResult]
    answer: str
    cited_indices: list[int]
    warnings: list[str] = field(default_factory=list)

    def render(self) -> str:
        """Format the final terminal output with explicit source attribution."""
        lines: list[str] = []
        if self.mode == "local":
            lines.append("Answer (local extractive summary, not an LLM answer):")
            lines.append(self.answer.strip())
            lines.append("")
            lines.append("Sources (all retrieved results):")
            for number, result in enumerate(self.results, start=1):
                lines.append(_format_source(number, result))
        else:
            lines.append("Answer:")
            lines.append(self.answer.strip())
            lines.append("")
            lines.append("Sources:")
            if self.cited_indices:
                for number in self.cited_indices:
                    lines.append(_format_source(number, self.results[number - 1]))
            else:
                lines.append("(none — the model did not cite any of the numbered search results)")

        if self.warnings:
            lines.append("")
            lines.append("Warnings:")
            for warning in self.warnings:
                lines.append(f"- {warning}")

        return "\n".join(lines).rstrip() + "\n"


def _format_source(number: int, result: SearchResult) -> str:
    """Format one source line as ``[n] Title — URL`` (or ``[n] URL``)."""
    if result.title:
        return f"[{number}] {result.title} — {result.url}"
    return f"[{number}] {result.url}"


def run_agent(
    question: str,
    config: Config,
    options: RunOptions | None = None,
    *,
    opener: OpenerDirector | None = None,
) -> AgentResult:
    """Answer one question using Serqo search results and an optional LLM.

    Args:
        question: User question; must be non-empty.
        config: Resolved configuration with API keys and the LLM endpoint.
        options: Search and mode options (top-N, snippet limit, gl/hl, no_llm).
        opener: Optional urllib opener forwarded to HTTP clients (tests use a
            proxy-free opener so local mock servers are never bypassed).

    Returns:
        AgentResult containing the answer, cited indices, and warnings.

    Raises:
        UsageError, ConfigError, EmptyResultsError, SearchError, LLMError
        subclasses for the classified failure modes.
    """
    cleaned_question = (question or "").strip()
    if not cleaned_question:
        raise UsageError("A non-empty question is required.")

    active_options = options or RunOptions()
    if not 1 <= active_options.max_results <= MAX_ALLOWED_RESULTS:
        raise UsageError(
            f"--max-results must be between 1 and {MAX_ALLOWED_RESULTS}."
        )
    if active_options.max_snippet_chars < MIN_SNIPPET_CHARS:
        raise UsageError(
            f"--max-snippet-chars must be at least {MIN_SNIPPET_CHARS}."
        )

    # Constructing the client validates the search key without making a call.
    serqo_client = SerqoClient(
        config.serqo_api_key,
        timeout=config.serqo_timeout,
        opener=opener,
    )

    # Validate LLM configuration before the paid search request.
    if not active_options.no_llm and not config.llm_configured:
        missing = ", ".join(config.missing_llm_fields())
        raise ConfigError(
            f"LLM is not configured (missing: {missing}). "
            "Set LLM_BASE_URL, LLM_API_KEY, and LLM_MODEL, or run with --no-llm "
            "for a local extractive summary."
        )

    # --- Search and trim to title/url/snippet only. ---
    envelope = serqo_client.search(
        cleaned_question,
        gl=active_options.gl,
        hl=active_options.hl,
    )
    results = trim_results(
        envelope,
        max_results=active_options.max_results,
        max_snippet_chars=active_options.max_snippet_chars,
    )

    # --- Local fallback: no LLM call, explicitly labelled extractive output. ---
    if active_options.no_llm:
        return AgentResult(
            question=cleaned_question,
            mode="local",
            results=results,
            answer=build_local_summary(cleaned_question, results),
            cited_indices=list(range(1, len(results) + 1)),
        )

    # --- LLM answer grounded on the numbered search context. ---
    llm_client = ChatCompletionClient(
        base_url=config.llm_base_url,
        api_key=config.llm_api_key,
        model=config.llm_model,
        timeout=config.llm_timeout,
        opener=opener,
    )
    messages = build_messages(cleaned_question, results)
    answer = llm_client.complete(messages)

    report = extract_citations(answer, len(results))
    warnings: list[str] = []
    if not report.cited_indices:
        warnings.append(
            "The model did not include any [n] citation markers; "
            "no sources are attributed to this answer."
        )
    if report.invalid_indices:
        markers = ", ".join(f"[{number}]" for number in report.invalid_indices)
        warnings.append(
            "The model used citation markers that do not match the provided "
            f"results and were ignored: {markers}."
        )

    return AgentResult(
        question=cleaned_question,
        mode="llm",
        results=results,
        answer=answer,
        cited_indices=report.cited_indices,
        warnings=warnings,
    )
