# SERP API benchmark summary

- **Mode:** live
- **Window (UTC):** 2026-12-23T08:26:01.961Z → 2026-12-23T08:26:25.172Z
- **Attempted:** 20
- **HTTP 2xx:** 20
- **Schema-valid:** 20
- **Nonempty:** 20
- **Valid empty:** 0
- **Failed:** 0
- **Cache hit / miss / unknown:** 0 / 20 / 0
- **Nonempty pages complete:** 20 / 20
- **Result items complete:** 200 / 200
- **Latency n (schema-valid, not marked cache hit):** 20
- **Latency min / max (ms):** 752.808 / 1246.315
- **Median (ms, requires n≥20):** 775.587
- **P95 (ms, requires n≥50):** suppressed
- **Credits headers observed:** 20 / 20 (sum 20)
- **Actual credits (settled headers, complete coverage):** 20
- **Actual credits per 1,000 nonempty:** 1000
- **Estimated credits (documented rule):** 20
- **Account available credits (before → after):** 657 → 637

**Cost basis:** observed_settled_response_headers — actual credits from settled_response_headers.  
**Completeness definition:** all result items on a nonempty page have non-empty title, url, and snippet strings.  
**Latency definition:** client-observed duration from request start to full body; cache hits excluded from schemaValidUncached.

## Limitations

- One attempt per query; no automatic retries.
- Latency is client-observed from request start to full body; one geographic origin and one network path only.
- Completeness checks only non-empty title/url/snippet strings; it does not verify ranking accuracy or relevance.
- Actual credits are taken from settled x-credits-used headers only when every attempt has a valid header; otherwise actualCredits stays null.
- Small samples: p95 is suppressed below 50 samples; medians below 20 samples are suppressed.
