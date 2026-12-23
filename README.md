# Serqo API Examples

Runnable Python and Node.js examples for the Serqo Search API. The examples use only the standard library of their runtime and need no package installation.

## Examples

### Python Rank Tracker

Check where a domain ranks in Google web results for one or more keywords. The CLI supports pagination, CSV output, and configurable country and language settings.

[Read the setup, options, and limits](./python-rank-tracker/)

### AI Search Agent

Answer a question using Serqo Google web results. The example can call an OpenAI-compatible LLM and return numbered source citations, or run with `--no-llm` to print a local extractive summary.

[Read the setup, options, and limits](./ai-search-agent/)

### SERP API Benchmark Harness

Run a capped 20-request Google web pilot with offline fixture tests, explicit outcome buckets, nearest-rank percentile thresholds, settled credit-header accounting, and sanitized 2026-12-23 result artifacts.

[Read the method, results, and limits](./serp-api-benchmark/)

## Requirements

- Python 3.10 or newer for the Python examples.
- Node.js 20 or newer for the benchmark harness.
- A Serqo API key from [the Serqo console](https://serqo.io/console/keys).
- An LLM endpoint, API key, and model name if you want generated answers in the AI Search Agent.

Search API usage consumes Serqo credits; see [pricing](https://serqo.io/pricing).

## Quick start

```sh
git clone https://github.com/serqo-io/serqo-examples.git
cd serqo-examples
export SERQO_API_KEY="your-api-key"
```

Run the rank tracker from the repository root:

```sh
python3 python-rank-tracker/rank_tracker.py --keyword "best cloud database" --domain example.com --gl us --hl en --output ranks.csv
```

Run the AI search agent without an LLM:

```sh
(cd ai-search-agent && python3 -m ai_search_agent --no-llm "Which SERP API supports Google and Bing?")
```

Run the benchmark harness tests, then a capped live pilot:

```sh
(cd serp-api-benchmark && npm test)
(cd serp-api-benchmark && node bin/serp-bench.mjs --mode live --queries fixtures/queries.fixture.json --out runs/live-check --max-requests 20 --timeout-ms 20000 --delay-ms 300 --confirm-live)
```

For environment setup, LLM configuration, full option lists, output formats, and error handling, see the README in each example.

## Tests

From the repository root:

```sh
python3 -m unittest discover -s python-rank-tracker/tests -v
python3 -m unittest discover -s ai-search-agent/tests -v
node --test serp-api-benchmark/test/*.test.mjs
```

All suites are offline.

## Documentation

- [Search API documentation](https://serqo.io/docs/search-api)
- [OpenAPI specification](https://serqo.io/openapi.yaml)
- [SDK documentation](https://serqo.io/docs/sdks)

## License

[MIT](./LICENSE)
