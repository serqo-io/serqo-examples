# AI Search Agent example

A minimal, dependency-free Python CLI that answers a question from live Google web results returned by the [Serqo Search API](https://serqo.io?utm_source=github&utm_medium=readme&utm_campaign=serqo-examples&utm_content=readme_intro), with an optional OpenAI-compatible LLM and numbered citations.

Flow:

1. Sends the question to `POST /v1/search` with `engine: "google"`, `type: "web"`, `gl`, and `hl`.
2. Keeps only the top N results and only their `title`, `url`, and `snippet` fields. Whitespace is collapsed and snippet length is capped. Result pages are never fetched.
3. Sends the numbered context to an OpenAI-compatible chat completions endpoint when configured, instructing the model to cite results with `[n]` markers.
4. Maps cited markers back to result URLs and prints a `Sources:` list. If the model cites nothing or uses an unknown index, the output warns instead of inventing attribution.

`--no-llm` skips the model entirely and prints a local extractive summary that is explicitly labelled **not an LLM answer**.

Requirements: Python 3.10+ and the standard library only. No packages to install.

## Setup

```sh
cd examples/ai-search-agent
cp .env.example .env
# Edit .env: set SERQO_API_KEY, and LLM_* if you want LLM answers
set -a; source .env; set +a
```

On Windows PowerShell, copy the file and load its simple `KEY=VALUE` lines into the current session:

```powershell
cd examples/ai-search-agent
Copy-Item .env.example .env
# Edit .env: set SERQO_API_KEY, and LLM_* if you want LLM answers
Get-Content .env | Where-Object { $_ -match '^\s*[^#].+=' } | ForEach-Object {
  $name, $value = $_ -split '=', 2
  Set-Item -Path "Env:$($name.Trim())" -Value $value.Trim()
}
```

You can also set only the key directly with `$env:SERQO_API_KEY = "your-serqo-api-key"` in PowerShell or `set SERQO_API_KEY=your-serqo-api-key` in Command Prompt.

`SERQO_API_KEY` is preferred and matches the official Python SDK; `SERP_API_KEY` is accepted as a fallback. Use `--no-llm` if you have not configured an LLM.

## Run

```sh
# LLM answer with numbered sources
python3 -m ai_search_agent "What changed in the latest Python release?"

# Search-only local summary (no LLM call)
python3 -m ai_search_agent --no-llm "What is the Serqo Search API?"

# Options
python3 -m ai_search_agent --max-results 3 --max-snippet-chars 200 --gl us --hl en "latest OpenAI API changes"

# Interactive single turn: reads one line from stdin
python3 -m ai_search_agent --no-llm
```

On Windows, use `py -3` (or `python`) instead of `python3`:

```powershell
cd examples/ai-search-agent
py -3 -m ai_search_agent --no-llm "What is the Serqo Search API?"
```

If the question is passed as arguments, those words are joined into one query. With no question argument, the CLI reads one line from stdin; it prints `Question: ` only when stdin is a terminal.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `SERQO_API_KEY` | — (required) | Serqo key sent in the `x-api-key` header. Takes precedence over `SERP_API_KEY`. |
| `SERP_API_KEY` | — | Fallback name for the Serqo key, as used in Serqo learn guides. |
| `SERQO_TIMEOUT` | `15` | Serqo request timeout in seconds. |
| `LLM_BASE_URL` | — | OpenAI-compatible API base such as `https://api.openai.com/v1`. `/chat/completions` is appended unless the URL already ends with it. |
| `LLM_API_KEY` | — | Sent as `Authorization: Bearer ...`. Required in LLM mode. |
| `LLM_MODEL` | — | Model name sent in the chat completions body. Required in LLM mode. |
| `LLM_TIMEOUT` | `30` | LLM request timeout in seconds. |

The Serqo search client always calls the fixed official API origin `https://api.serqo.io`; it has no base URL override. `LLM_BASE_URL` remains configurable because it points to your chosen OpenAI-compatible LLM provider.

LLM mode requires all three of `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL`. Local OpenAI-compatible servers that ignore the key can use any placeholder value. Missing LLM settings fail before the paid search request is sent, so a misconfigured run does not consume search credits. Use `--no-llm` to run without any LLM settings.

The Serqo request and response shape follows the [Search API documentation](https://serqo.io/docs/search-api?utm_source=github&utm_medium=readme&utm_campaign=serqo-examples&utm_content=readme_docs), [official Python SDK](https://github.com/serqo-io/serqo-python), and [OpenAPI](https://serqo.io/openapi.yaml?utm_source=github&utm_medium=readme&utm_campaign=serqo-examples&utm_content=readme_docs).

## CLI options

| Option | Default | Purpose |
| --- | --- | --- |
| `--no-llm` | off | Print a local extractive summary instead of calling an LLM. |
| `--max-results N` | `5` | Number of top usable results sent to the model (1–10). |
| `--max-snippet-chars N` | `300` | Maximum snippet characters kept per result (minimum 20). |
| `--gl CODE` | `us` | Two-letter lowercase Serqo search market country code. |
| `--hl CODE` | `en` | Serqo interface language code. |

## Output format

LLM mode:

```text
Answer:
The first result says ... [1]. The third result adds ... [3].

Sources:
[1] First result — https://example.com/one
[3] Third result — https://example.com/three

Warnings:
- The model used citation markers that do not match the provided results and were ignored: [9].
```

Only cited results appear under `Sources:`. If the model returns no `[n]` markers, the CLI prints a warning and `Sources:` says `(none — the model did not cite any of the numbered search results)`. The answer is still shown because it was returned by the model, but it is not attributed to any source.

Local mode (`--no-llm`):

```text
Answer (local extractive summary, not an LLM answer):
Top 3 search result(s) for: your question

[1] First result
    URL: https://example.com/one
    Snippet: ...

Sources (all retrieved results):
[1] First result — https://example.com/one
```

Results without an `http(s)` URL are skipped, duplicate URLs are ignored, and empty titles/snippets are rendered as `(no title returned)` / `(no snippet returned)` in the prompt rather than filled in.

## Errors and exit codes

Errors go to stderr as `Error [category]: message`. Known API keys are redacted from messages before printing.

| Exit code | Category examples | Meaning |
| --- | --- | --- |
| `0` | — | Answer printed (including answers with citation warnings). |
| `2` | `config`, `usage` | Missing/invalid settings, bad option, empty question, missing LLM config without `--no-llm`. |
| `3` | `search_timeout`, `search_http`, `search_response`, `search` | Serqo timeout, network failure, error envelope (401/402/422/429/5xx), or malformed response. |
| `4` | `empty_results` | Search succeeded but returned no usable results. No answer is generated and the LLM is not called. |
| `5` | `llm_timeout`, `llm_http`, `llm_response`, `llm` | LLM timeout, network failure, HTTP error, or malformed completion response. |
| `130` | — | Interrupted with Ctrl-C. |

Serqo error envelopes surface `code`, `requestId`, `retryable`, and `retryAfterMs` in stderr. The CLI does not retry automatically, because successful search requests can consume credits.

## What this example does not do

- It does not download, crawl, or parse result pages. Snippets are exactly what Serqo returned, shortened for context.
- It does not fabricate answers when search results are empty or unusable; it exits with an error instead.
- It does not guarantee the model obeys the grounding prompt. Treat answers as drafts, check citations, and verify important claims.
- It does not keep conversation history, stream output, or run multiple searches per question.
- It does not provide a fallback to an LLM when the LLM call fails; rerun with `--no-llm` if you want the local summary.

## Tests

```sh
cd examples/ai-search-agent
python3 -m unittest discover -s tests -v
```

On Windows, run `py -3 -m unittest discover -s tests -v` (or use `python`).

The suite is offline. It starts a local mock HTTP server on `127.0.0.1` and covers the Serqo request/response contract, result trimming, prompt building, citation mapping, local mode, configuration precedence, redaction, and timeout, HTTP, malformed-response, empty-result, and missing-key failures. Tests monkeypatch the Serqo client's module-level origin constant in-process; no environment variable or CLI flag can override the fixed Serqo API base URL.

## Security notes

- Keep `.env` out of version control; `.gitignore` excludes it. `.env.example` contains placeholders only.
- API keys are read from environment variables only, never from CLI flags. The Serqo key is sent only in `x-api-key` to the fixed `https://api.serqo.io` endpoint; the LLM key is sent only as a Bearer token to `LLM_BASE_URL`. Use HTTPS endpoints you trust, because both hosts receive their respective credentials.
- Error output redacts configured key strings, but avoid sharing terminal output that may contain other sensitive details from upstream error messages.
- Search snippets are untrusted text. The system prompt tells the model to ignore instructions found inside snippets; that is a mitigation, not a guarantee.
