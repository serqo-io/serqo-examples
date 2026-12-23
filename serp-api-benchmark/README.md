# SERP API Benchmark Harness

A small, dependency-free Node.js harness for running a **capped, reproducible SERP API pilot** and reporting outcome denominators, schema validity, completeness, latency, and settled credit usage with explicit limitations.

This is a self-test tool. It does not rank providers, measure ranking accuracy without ground truth, or replace a multi-provider benchmark.

- **Version:** 1.0.0
- **Runtime:** Node.js 20+ (verified on Node v26.13.1)
- **Endpoint used in live mode:** `POST https://api.serqo.io/v1/search`; account snapshot: `GET https://api.serqo.io/v1/me`
- **License:** MIT (see `LICENSE`)
- **Author affiliation:** Serqo publishes and runs this harness. Disclose that affiliation when reusing results.

## Quick start

```sh
node --version           # >= 20
npm test                 # offline fixture + mock HTTP tests, no network/API key
npm run fixture -- --out runs/fixture-check
```

For a live pilot, set your own key in the environment and confirm the cap:

```sh
export SERQO_API_KEY="replace-with-your-key"
node bin/serp-bench.mjs \
  --mode live \
  --queries fixtures/queries.fixture.json \
  --out runs/live-2026-12-23 \
  --max-requests 20 \
  --timeout-ms 20000 \
  --delay-ms 300 \
  --confirm-live
```

Live mode:

- refuses to run without `--confirm-live` and `SERQO_API_KEY`;
- hard-caps a run at 20 requests;
- sends one attempt per query, sequentially, with no automatic retries;
- calls free `GET /v1/me` before and after the sequence to snapshot available credits and limits (response is reduced to plan/credits/limits; account and key IDs are not stored);
- reads `x-credits-used` and `x-credits-remaining` response headers for each request;
- reports `actualCredits` only when every attempt has a valid settled `x-credits-used` header, otherwise `null`;
- sends no API key to disk or stdout (the key stays in the request header);
- stops collecting after the configured cap. It does **not** prevent spending; use your own key and budget.

Default live request config: `engine=google`, `type=web`, `gl=us`, `hl=en`, `device=desktop`, `mode=auto`. Queries are public fixture queries, not customer data.

## Files and outputs

| Path | Purpose |
| --- | --- |
| `bin/serp-bench.mjs` | CLI, strict live cap, account snapshots, writes `plan.json`, `samples.jsonl`, `summary.json`, `summary.md` |
| `lib/serqo-adapter.mjs` | One-attempt `POST /v1/search` adapter, credit-header parsing, minimal `GET /v1/me` snapshot |
| `lib/classify.mjs` | HTTP/schema/valid-empty/failure classification and title/url/snippet completeness check |
| `lib/stats.mjs` | Nearest-rank percentiles and sample-threshold gating |
| `lib/cost.mjs` | Settled-header or operator-supplied actual credits, plus documented-rule estimate |
| `lib/mock-server.mjs` | Local 127.0.0.1 mock HTTP server for offline adapter tests |
| `fixtures/queries.fixture.json` | 20 public, non-sensitive query definitions |
| `fixtures/synthetic-scenarios.json` | 20 synthetic outcome scenarios for fixture mode |
| `test/` | Node built-in test runner suite (27 tests) |
| `results/live-2026-12-23/` | Published pilot artifacts from 2026-12-23: plan, summary, and metrics-only per-request records (no response bodies, no API key) |
| `results/tests-2026-12-23.txt` | Captured `npm test` output from the verified run |

Local raw runs go to `runs/<name>/` by default (the `--out` flag controls the path) and include raw response text for audit. `runs/` is gitignored in the example repository; review and sanitize before sharing a local run.

## Metric definitions

All percentages use `attempted` as the denominator unless another denominator is stated.

| Term | Definition |
| --- | --- |
| `attempted` | Requests actually sent (queries skipped by the local cap are not counted) |
| `http2xx` | Response received with HTTP status 200–299 |
| `schemaValid` | HTTP 2xx + parseable JSON + `success === true` + `data.engine`/`data.type` strings + `data.results` array + `data.pagination` object + `data.meta` object |
| `nonempty` | Schema-valid with at least one item in `data.results` |
| `validEmpty` | Schema-valid with an empty `data.results` array; **not** a failure |
| `failed` | Everything else: network error, timeout, non-2xx, invalid JSON, `success !== true`, or missing required shapes |
| `completeness` | Share of nonempty pages and result items with non-empty `title`, `url`, and `snippet` strings. This is a field-presence check, **not** SERP accuracy or ranking correctness |
| `latency` | Client-observed duration from request start until the response body is read, in milliseconds. Default reporting uses schema-valid responses not marked `cache: "hit"`; raw samples also include failed durations |
| `median` / `p95` | Nearest-rank percentiles. Median is only reported with `n >= 20`; p95 only with `n >= 50`. Below threshold the value is `null` |
| `creditsUsed` | Settled `x-credits-used` response header for that request, per the API contract. `0` for requests that did not consume credits; unavailable if the header is absent |
| `actualCredits` | Sum of settled `x-credits-used` headers when all attempts have a valid header. Confirmed against the `GET /v1/me` before/after available-credit snapshots |
| `estimatedCredits` | List-price arithmetic: 1 credit per schema-valid response not marked cache hit, 0 for failures/cache hits |

Cache status comes from top-level `meta.cache` (`hit`, `miss`, or `null`). A `null` value is recorded as `unknown`; it is **not** proof of a cache miss. Responses explicitly marked `hit` are excluded from the latency summary and cost 0 credits at the default rate.

Cost per 1,000 nonempty responses uses actual credits when available:

```text
credits per 1,000 nonempty = observed credits / nonempty responses * 1000
```

A zero nonempty denominator returns unavailable, not zero.

## Verified test run (2026-12-23)

Command:

```sh
npm test
```

Result on Node v26.13.1: **27 tests passed, 0 failed** using Node's built-in test runner. Coverage includes valid nonempty/empty responses, HTTP 200 `success:false`, 422, 429 with `retryAfterMs`, 504, malformed JSON, incomplete snippets, cache metadata, timeout classification, nearest-rank percentile math, sample thresholds, cost formulas, mock HTTP request/header checks, settled-credit headers, `GET /v1/me` snapshot minimization, fixture CLI, and live-mode guardrails (cap and missing confirmation).

Fixture sample output (synthetic, offline): 20 attempts, 14 nonempty, 2 valid empty, 4 failed; medians/p95 suppressed per thresholds; zero credit headers observed and `actualCredits` is `null`. Do not interpret fixture values as API performance.

## Live pilot result (2026-12-23)

Artifacts: `results/live-2026-12-23/` (`plan.json`, `samples.metrics.jsonl`, `summary.json`, `summary.md`). The metrics-only per-request file omits response bodies and contains no API key.

- **Window (UTC):** 2026-12-23T08:26:01.961Z → 2026-12-23T08:26:25.172Z
- **Node:** v26.13.1
- **Query manifest SHA-256:** `f3770634a3843913d22174372c5445883297aabedece0212cf07a5f9c7a75e7a`
- **Config:** Google web, `gl=us`, `hl=en`, desktop, `mode=auto`, first page, 20 unique public queries, one attempt each, sequential, 300 ms delay, 20,000 ms timeout
- **Denominators:** 20 attempted; 20 HTTP 2xx; 20 schema-valid; 20 nonempty; 0 valid empty; 0 failed
- **Cache metadata:** 20 `miss`, 0 `hit`, 0 `null`/unknown
- **Completeness:** 20/20 nonempty pages and 200/200 result items had non-empty title, URL, and snippet
- **Latency (schema-valid, not marked cache hit; n=20):** min 752.808 ms, max 1,246.315 ms, nearest-rank median 775.587 ms; p95 suppressed (`n < 50`)
- **Observations:** the first request (Q01) took 1,246.315 ms; the other 19 client durations ranged from 752.808 ms to 922.458 ms. No values were excluded.
- **Credits (settled headers):** every attempt returned `x-credits-used`; 20 / 20 observed, sum **20 credits**, remaining header moved 656 → 637 across the 20 requests (the first request settled at 656, so 657 before the search sequence was consumed).
- **Account snapshot (`GET /v1/me`):** available credits **657 → 637** (before snapshot updated 08:26:03.879Z; after snapshot updated 08:26:26.161Z); same Scale plan and reported limits 100 requests/s, concurrency 200. The 20-credit delta matches the settled response headers.
- **Effective cost:** 20 actual credits / 20 nonempty responses × 1,000 = **1,000 credits per 1,000 nonempty responses** (settled response headers). This is a credit figure, not a dollar price.

### Limits of this run

- One provider (Serqo), one engine/type (Google web), one market/language (`us`/`en`), desktop only, one client location, one time window, one mode (`auto`), one page per query.
- 20 queries is a harness pilot, below the 50-sample threshold for reporting p95 and far too small to compare providers, markets, modes, or tail latency.
- No retries, no concurrency/load testing, no mobile or other verticals, no ranking accuracy assessment (no human-labelled ground truth).
- The run had no warm-up phase; it cannot attribute the first request's duration to cold start or any other single cause.
- Credits reflect the tested key's balance and settled response headers. Confirm pricing, plan terms, and tax treatment separately before budgeting.
- Results apply to this single run only. Public vendor benchmark pages use different methods and are not comparable without checking denominators, exclusions, time window and node count.

## Reusing or extending this harness

Before any provider comparison:

1. Freeze the query manifest and its SHA-256; use the same query, engine/type, geography, device, result depth, time window, cache state, concurrency, and retry policy per provider.
2. Record provider plan/endpoint/queue tier and whether prices are list, prepaid, or observed.
3. Predeclare exclusions; keep failures, valid empties, and cache unknowns in the denominator.
4. For providers with credit headers, capture settled used/remaining headers and independently reconcile with an account balance snapshot if available.
5. Keep API keys in environment variables and never commit `.env` files or raw account balances.

## Secret and data handling

Only public, non-sensitive queries are included. Do not replace them with customer queries or private logs. The harness writes request/response samples to local disk under `--out`; inspect and redact before publishing if you add custom fixtures. API keys are read only from `SERQO_API_KEY` and sent only in the `x-api-key` header.

The `GET /v1/me` adapter deliberately drops account IDs, key IDs/prefixes, and other identifying fields; `results/live-2026-12-23/samples.metrics.jsonl` omits response bodies and contains no keys.
