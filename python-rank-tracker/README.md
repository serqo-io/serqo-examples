# Python Rank Tracker

A small, dependency-free Python project that checks where a domain ranks in Google web results for one or more keywords using the [Serqo Search API](https://serqo.io/docs?utm_source=github&utm_medium=readme&utm_campaign=serqo-examples&utm_content=readme_docs) and writes the result as CSV.

It uses only the Python standard library (`urllib`, `json`, `csv`, `argparse`, `unittest`) and targets Python 3.10+.

## What it does

- Reads keywords from `--keyword` (repeatable) or `--keywords-file` (one per line, `#` comments and blank lines ignored).
- Queries `POST https://api.serqo.io/v1/search` with `engine: "google"`, `type: "web"`, and your fixed `gl` / `hl` market.
- Matches the target by hostname boundary, so `example.com` matches `example.com` and `blog.example.com` but not `notexample.com` or `example.com.evil.test`. If the target includes a URL path, results must also match that path prefix at a segment boundary.
- Follows the API's `data.pagination.hasNext` / `nextStart` (or `nextCursor` when `nextStart` is absent) up to `--pages` pages.
- Writes one CSV row per keyword with the API's `position` as `rank`; misses are recorded as `rank` empty with `status=not_found`. No rank is inferred or fabricated.

## Get an API key

Create a key in the Serqo console: [serqo.io/console/keys](https://serqo.io/console/keys?utm_source=github&utm_medium=readme&utm_campaign=serqo-examples&utm_content=readme_keys) (new accounts include 500 one-time credits; see [serqo.io/pricing](https://serqo.io/pricing?utm_source=github&utm_medium=readme&utm_campaign=serqo-examples&utm_content=readme_pricing)).

Set it as an environment variable. The example prefers `SERQO_API_KEY` (the name used by the official Python SDK) and also accepts `SERP_API_KEY` as a fallback.

```sh
export SERQO_API_KEY="your-serqo-api-key"
# or: export SERP_API_KEY="your-serqo-api-key"
```

Windows PowerShell:

```powershell
$env:SERQO_API_KEY = "your-serqo-api-key"
# or: $env:SERP_API_KEY = "your-serqo-api-key"
```

Command Prompt:

```bat
set SERQO_API_KEY=your-serqo-api-key
```

If you want to keep values in a local `.env`, copy `.env.example` to `.env`, edit it, and load it yourself. The script does **not** load `.env` automatically:

```sh
cp .env.example .env
# edit .env, then:
set -a; . ./.env; set +a
```

On Windows, copy the file with `Copy-Item .env.example .env` in PowerShell or `copy .env.example .env` in Command Prompt. Neither shell has a direct `source` equivalent for `.env` files, so set variables in the session or load simple `KEY=VALUE` lines in PowerShell:

```powershell
Get-Content .env | Where-Object { $_ -match '^\s*[^#].+=' } | ForEach-Object {
  $name, $value = $_ -split '=', 2
  Set-Item -Path "Env:$($name.Trim())" -Value $value.Trim()
}
```

Optional environment variables:

| Variable | Purpose |
| --- | --- |
| `SERQO_API_KEY` | Preferred API key variable. |
| `SERP_API_KEY` | Fallback API key variable. |

The example always calls the fixed official API origin `https://api.serqo.io`; it does not read a base URL setting from the environment or CLI.

Never commit `.env`, real keys, or shell history containing keys.

## Run

No installation step is required because there are no third-party dependencies.

```sh
cd examples/python-rank-tracker

# One keyword, CSV to a file
python3 rank_tracker.py \
  --keyword "best cloud database" \
  --domain example.com \
  --gl us --hl en \
  --output ranks.csv

# Multiple keywords in a file, up to 2 result pages per keyword
python3 rank_tracker.py \
  --keywords-file keywords.txt \
  --domain https://example.com/docs \
  --gl us --hl en \
  --pages 2 \
  --output ranks.csv

# CSV to stdout (summary goes to stderr)
python3 rank_tracker.py --keyword "vector database" --domain example.com
```

The commands above use `python3` and POSIX line continuations. On Windows, use `py -3` (or `python`) and, in PowerShell, backticks for line continuations:

```powershell
cd examples/python-rank-tracker
py -3 rank_tracker.py `
  --keyword "best cloud database" `
  --domain example.com `
  --gl us --hl en `
  --output ranks.csv
```

In Command Prompt, write the arguments on one line:

```bat
cd examples\python-rank-tracker
py -3 rank_tracker.py --keyword "best cloud database" --domain example.com --gl us --hl en --output ranks.csv
```

Example `keywords.txt`:

```text
# one keyword per line
best cloud database
open source vector database
```

Useful options:

| Option | Default | Notes |
| --- | --- | --- |
| `--keyword TEXT` | - | Repeatable. |
| `--keywords-file PATH` | - | Repeatable; UTF-8, blank lines and `#` comments skipped. Duplicate keywords are checked once. |
| `--domain DOMAIN_OR_URL` | required | Domain or URL; see matching rules above. |
| `--gl CODE` | `us` | Two-letter lowercase market country code. |
| `--hl CODE` | `en` | Interface language code. |
| `--start N` | `0` | Initial offset, `0`-`1000000`. Following pages use the API's `nextStart` / `nextCursor`. |
| `--pages N` | `1` | Maximum pages per keyword. Each page is a separate billed search request. |
| `--output PATH` | stdout | Writes CSV to a file, creating parent directories if needed. |
| `--timeout SECONDS` | `30` | Per-request timeout. |

## CSV output

Columns, in order:

| Column | Description |
| --- | --- |
| `keyword` | Keyword that was checked. |
| `domain` | Normalized target (host, plus path when supplied). |
| `gl`, `hl` | Market and language sent to the API. |
| `rank` | API `data.results[].position` for the first matching result; empty when `not_found` or `error`. |
| `matched_url`, `matched_title` | Matching result URL and title; empty when not found or on error. |
| `checked_at` | UTC time in ISO 8601 (`YYYY-MM-DDTHH:MM:SSZ`). |
| `pages_checked` | Number of pages requested for this keyword. |
| `status` | `found`, `not_found`, or `error`. |
| `error_type` | Empty on success; otherwise `config_error` (CLI exits before rows), `network_error`, `timeout`, `http_error`, or `parse_error`. |
| `http_status` | HTTP status for `http_error`, otherwise empty. |
| `error_message` | Short classified error summary (API error code/message, timeout, parse failure). Never contains the API key. |

## Error handling and exit codes

- Per-keyword failures become `status=error` rows instead of aborting the batch. HTTP errors include the API error code/message and `retryAfterMs` when present.
- Parse errors cover invalid JSON, a response whose `success` is not `true`, a missing/invalid `data.results`, and a matched item without a valid integer `position`.
- No automatic retries are performed because successful searches can consume credits. For a `429`, wait at least the reported `retryAfterMs` before re-running; for lost responses, use an idempotency key with the official SDK or HTTP headers.
- CLI exit codes: `0` when every row is `found`/`not_found`, `1` when at least one row is `error`, `2` for configuration/input errors (missing key, invalid options, missing keyword file). The CSV is still written when exit code is `1`.

## Tests

Tests are fully offline and use a local `127.0.0.1` mock HTTP server; no API key or external network is needed.

```sh
cd examples/python-rank-tracker
python3 -m unittest discover -s tests
```

On Windows, run `py -3 -m unittest discover -s tests` (or `python -m unittest discover -s tests`).

Add `-v` for per-test names. Coverage includes found/not-found results, subdomain and lookalike boundaries, optional URL path matching, `nextStart` and `nextCursor` pagination, `--start`, `--pages` limits, HTTP errors, timeouts, network errors, parse errors, missing API keys, CLI batch/file input, fixed API origin handling, and CSV output. Tests monkeypatch the module-level API origin constant in-process; the CLI and environment expose no base URL override.

## Limits and known boundaries

- Google web only, desktop only. The example does not check images/news/videos, Bing, or rich SERP features such as ads or local packs; it only inspects organic `data.results`.
- Fixed country/language market via `gl` and `hl`. It does not implement city-level targeting, UULE, `location`, device emulation, or mobile ranking checks (the public API currently supports `device: "desktop"` only).
- Ranks come from the API's `position` field. Rank numbers are not adjusted for enhanced results outside `data.results`, missing intermediate positions, or duplicate URLs.
- Domain matching is hostname-based (exact host or subdomain) plus an optional URL path prefix. A target of `www.example.com` does not match `example.com`.
- `--pages` is a hard cap; pagination stops early on `hasNext=false`, a missing/non-increasing `nextStart` without a usable `nextCursor`, or a match. Pages are billed individually.
- No scheduling, historical storage, concurrency, retry queue, or rate-limit backoff is built in.
- This example does not load `.env` automatically; set the variables in your shell session or load the file yourself (see Setup).

## API contract and security notes

The request/response shape follows the public Serqo API reference ([Search API docs](https://serqo.io/docs/search-api?utm_source=github&utm_medium=readme&utm_campaign=serqo-examples&utm_content=readme_docs), [official Python SDK](https://github.com/serqo-io/serqo-python), [OpenAPI](https://serqo.io/openapi.yaml?utm_source=github&utm_medium=readme&utm_campaign=serqo-examples&utm_content=readme_docs)):

- `POST /v1/search` with JSON body fields `q`, `engine`, `type`, `gl`, `hl`, `start`, or `cursor` (never both `start` and `cursor`). Unknown fields such as `num` are rejected by the API and are not sent.
- API key is sent only in the `x-api-key` header. It is never accepted as a CLI argument, written to CSV, or included in error messages.
- Keep the key on a trusted server. Do not embed it in browser code, commit it, or log it. Rotate a key immediately if it leaks.
- See also the [rank-tracking guide](https://serqo.io/learn/serp-api-rank-tracking?utm_source=github&utm_medium=readme&utm_campaign=serqo-examples&utm_content=readme_guide).
