#!/usr/bin/env node
/**
 * SERP API benchmark CLI.
 *
 * Supports a fully synthetic fixture mode for parsing/statistics tests and a
 * capped live mode for Serqo Search API. Live mode never retries and never
 * prints or persists the API key. Only an explicit --confirm-live flag starts
 * real requests.
 */

import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import process from 'node:process';
import { classifyResponse } from '../lib/classify.mjs';
import { summarizeSamples } from '../lib/stats.mjs';
import { computeCost } from '../lib/cost.mjs';
import { searchOnce, getAccountSnapshot, DEFAULT_BASE_URL } from '../lib/serqo-adapter.mjs';

const HARD_LIVE_CAP = 20;
const DEFAULT_CONFIG = {
  engine: 'google',
  type: 'web',
  gl: 'us',
  hl: 'en',
  device: 'desktop',
  mode: 'auto',
};

function usage() {
  return `Usage:
  node bin/serp-bench.mjs --mode fixture --queries <file> --scenarios <file> --out <dir>
  node bin/serp-bench.mjs --mode live --queries <file> --out <dir> --max-requests 20 --confirm-live [--timeout-ms 15000] [--delay-ms 250]

Live mode requires SERQO_API_KEY in the environment and is hard-capped at ${HARD_LIVE_CAP} requests.`;
}

function parseArgs(argv) {
  const args = { mode: null, out: null, queries: null, scenarios: null, maxRequests: 20, timeoutMs: 15000, delayMs: 250, confirmLive: false };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--mode') args.mode = argv[++i];
    else if (arg === '--out') args.out = argv[++i];
    else if (arg === '--queries') args.queries = argv[++i];
    else if (arg === '--scenarios') args.scenarios = argv[++i];
    else if (arg === '--max-requests') args.maxRequests = Number(argv[++i]);
    else if (arg === '--timeout-ms') args.timeoutMs = Number(argv[++i]);
    else if (arg === '--delay-ms') args.delayMs = Number(argv[++i]);
    else if (arg === '--confirm-live') args.confirmLive = true;
    else if (arg === '--help' || arg === '-h') args.help = true;
    else throw new Error(`Unknown argument: ${arg}`);
  }
  return args;
}

async function readJson(file) {
  return JSON.parse(await fs.readFile(file, 'utf8'));
}

function baseResponse(query, results) {
  return {
    success: true,
    requestId: 'synthetic-fixture',
    data: {
      engine: 'google',
      type: 'web',
      query: { q: query.q, gl: 'us', hl: 'en' },
      searchInformation: { totalResults: results.length ? 1200 : 0, timeTakenSeconds: 0.21 },
      results,
      features: {},
      pagination: { page: 1, pageSize: results.length, start: 0, hasNext: false, nextStart: null, nextCursor: null },
      meta: { elapsedMs: 210 },
    },
    meta: { cache: 'miss' },
  };
}

function syntheticResult(position, complete = true) {
  return {
    position,
    title: complete ? `Synthetic result ${position}` : 'Synthetic result without snippet',
    url: `https://example.test/result-${position}`,
    snippet: complete ? 'Synthetic snippet for offline fixture testing.' : '',
    domain: 'example.test',
  };
}

/**
 * Build a deliberately synthetic HTTP result for fixture-mode tests.
 *
 * @param {string} scenario Scenario name.
 * @param {object} query Query fixture.
 * @returns {{status: number, body: string}}
 */
function makeSyntheticResponse(scenario, query) {
  const ok = baseResponse(query, [syntheticResult(1), syntheticResult(2)]);
  if (scenario === 'nonempty_complete') return { status: 200, body: JSON.stringify(ok) };
  if (scenario === 'nonempty_incomplete') {
    return { status: 200, body: JSON.stringify(baseResponse(query, [syntheticResult(1), syntheticResult(2, false)])) };
  }
  if (scenario === 'valid_empty') return { status: 200, body: JSON.stringify(baseResponse(query, [])) };
  if (scenario === 'valid_empty_cached') {
    const body = baseResponse(query, []);
    body.meta.cache = 'hit';
    return { status: 200, body: JSON.stringify(body) };
  }
  if (scenario === 'http_200_success_false') {
    return {
      status: 200,
      body: JSON.stringify({ success: false, requestId: 'synthetic-fixture', error: { code: 'SYNTHETIC_ERROR', message: 'Synthetic failure envelope', retryable: false } }),
    };
  }
  if (scenario === 'http_401') {
    return { status: 401, body: JSON.stringify({ success: false, requestId: 'synthetic-fixture', error: { code: 'UNAUTHORIZED', message: 'Synthetic unauthorized response', retryable: false } }) };
  }
  if (scenario === 'http_422') {
    return { status: 422, body: JSON.stringify({ success: false, requestId: 'synthetic-fixture', error: { code: 'UNSUPPORTED', message: 'Synthetic unsupported combination', retryable: false } }) };
  }
  if (scenario === 'http_429') {
    return {
      status: 429,
      body: JSON.stringify({ success: false, requestId: 'synthetic-fixture', error: { code: 'RATE_LIMITED', message: 'Synthetic rate limit', retryable: true, retryAfterMs: 1000 } }),
    };
  }
  if (scenario === 'http_504') {
    return {
      status: 504,
      body: JSON.stringify({ success: false, requestId: 'synthetic-fixture', error: { code: 'TIMEOUT', message: 'Synthetic gateway timeout', retryable: true } }),
    };
  }
  if (scenario === 'invalid_json') return { status: 200, body: 'not-json' };
  throw new Error(`Unknown synthetic scenario: ${scenario}`);
}

function summarizeCreditHeaders(samples) {
  const observed = samples.filter((sample) => Number.isInteger(sample.creditsUsed));
  return {
    header: 'x-credits-used',
    observed: observed.length,
    total: samples.length,
    sumObserved: observed.reduce((sum, sample) => sum + sample.creditsUsed, 0),
    allSettled: samples.length > 0 && observed.length === samples.length,
  };
}

function createSummary({
  mode,
  synthetic,
  startedAt,
  finishedAt,
  config,
  maxRequests,
  samples,
  queriesHash,
  actualCredits = null,
  actualCreditsSource = null,
  accountBefore = null,
  accountAfter = null,
}) {
  const stats = summarizeSamples(samples);
  const schemaValidUncached = Math.max(0, stats.schemaValid - stats.cache.hit);
  const credits = summarizeCreditHeaders(samples);
  const cost = computeCost({
    schemaValid: stats.schemaValid,
    nonempty: stats.nonempty,
    schemaValidUncached,
    cacheHit: stats.cache.hit,
    actualCredits,
    actualCreditsSource: actualCreditsSource || 'billing_console_or_statement',
  });
  return {
    schemaVersion: 2,
    mode,
    synthetic,
    startedAt,
    finishedAt,
    nodeVersion: process.version,
    queriesSha256: queriesHash,
    maxRequests,
    config,
    stats,
    credits,
    account: { before: accountBefore, after: accountAfter },
    cost,
    limitations: [
      'One attempt per query; no automatic retries.',
      'Latency is client-observed from request start to full body; one geographic origin and one network path only.',
      'Completeness checks only non-empty title/url/snippet strings; it does not verify ranking accuracy or relevance.',
      'Actual credits are taken from settled x-credits-used headers only when every attempt has a valid header; otherwise actualCredits stays null.',
      'Small samples: p95 is suppressed below 50 samples; medians below 20 samples are suppressed.',
    ],
  };
}

function markdownSummary(summary) {
  const s = summary.stats;
  const latency = s.latency.schemaValidUncached;
  const cost = summary.cost;
  const rows = [
    ['Mode', `${summary.mode}${summary.synthetic ? ' (synthetic, offline)' : ''}`],
    ['Window (UTC)', `${summary.startedAt} → ${summary.finishedAt}`],
    ['Attempted', s.attempted],
    ['HTTP 2xx', s.http2xx],
    ['Schema-valid', s.schemaValid],
    ['Nonempty', s.nonempty],
    ['Valid empty', s.validEmpty],
    ['Failed', s.failed],
    ['Cache hit / miss / unknown', `${s.cache.hit} / ${s.cache.miss} / ${s.cache.unknown}`],
    ['Nonempty pages complete', `${s.completeness.completeNonemptyPages} / ${s.completeness.nonemptyPages}`],
    ['Result items complete', `${s.completeness.completeItems} / ${s.completeness.itemsChecked}`],
    ['Latency n (schema-valid, not marked cache hit)', latency.count],
    ['Latency min / max (ms)', `${latency.minMs ?? '—'} / ${latency.maxMs ?? '—'}`],
    ['Median (ms, requires n≥20)', latency.medianMs ?? 'suppressed'],
    ['P95 (ms, requires n≥50)', latency.p95Ms ?? 'suppressed'],
    ['Credits headers observed', `${summary.credits.observed} / ${summary.credits.total} (sum ${summary.credits.sumObserved})`],
    ['Actual credits (settled headers, complete coverage)', cost.actualCredits ?? 'not available'],
    ['Actual credits per 1,000 nonempty', cost.actualCreditsPer1000Nonempty ?? 'unavailable'],
    ['Estimated credits (documented rule)', cost.estimatedCreditsAtStandardListRule],
    ['Account available credits (before → after)', summary.account.before?.ok && summary.account.after?.ok
      ? `${summary.account.before.credits.available} → ${summary.account.after.credits.available}`
      : 'not available'],
  ];
  return `# SERP API benchmark summary\n\n${rows.map(([k, v]) => `- **${k}:** ${v}`).join('\n')}\n\n**Cost basis:** ${cost.basis} — ${cost.note}.  \n**Completeness definition:** ${s.completeness.definition}.  \n**Latency definition:** ${s.latencyDefinition}.\n\n## Limitations\n\n${summary.limitations.map((line) => `- ${line}`).join('\n')}\n`;
}

async function runFixture(args, queries, queriesHash) {
  if (!args.scenarios) throw new Error('--scenarios is required in fixture mode');
  const scenarios = await readJson(args.scenarios);
  const queryById = new Map(queries.map((q) => [q.id, q]));
  const samples = [];
  const startedAt = new Date().toISOString();
  for (const [idx, scenario] of scenarios.entries()) {
    if (idx >= args.maxRequests) break;
    const query = queryById.get(scenario.queryId);
    if (!query) throw new Error(`Unknown queryId in scenarios: ${scenario.queryId}`);
    const response = makeSyntheticResponse(scenario.scenario, query);
    const durationMs = 100 + idx * 7;
    const classified = classifyResponse({ httpStatus: response.status, bodyText: response.body, durationMs });
    samples.push({
      index: idx + 1,
      timestamp: startedAt,
      synthetic: true,
      queryId: query.id,
      query: query.q,
      requested: DEFAULT_CONFIG,
      ...classified,
      rawBody: response.body,
    });
  }
  const finishedAt = new Date().toISOString();
  return { samples, startedAt, finishedAt };
}

async function runLive(args, queries, queriesHash) {
  if (!args.confirmLive) throw new Error('Live mode requires --confirm-live');
  const apiKey = process.env.SERQO_API_KEY;
  if (!apiKey) throw new Error('SERQO_API_KEY is not set');
  if (!Number.isInteger(args.maxRequests) || args.maxRequests < 1 || args.maxRequests > HARD_LIVE_CAP) {
    throw new Error(`--max-requests must be an integer from 1 to ${HARD_LIVE_CAP}`);
  }
  const samples = [];
  const startedAt = new Date().toISOString();
  const accountBefore = await getAccountSnapshot({ apiKey, baseUrl: DEFAULT_BASE_URL, timeoutMs: args.timeoutMs });
  const runQueries = queries.slice(0, args.maxRequests);
  for (const [idx, query] of runQueries.entries()) {
    const sample = await searchOnce({
      apiKey,
      query,
      config: DEFAULT_CONFIG,
      baseUrl: DEFAULT_BASE_URL,
      timeoutMs: args.timeoutMs,
    });
    samples.push({
      index: idx + 1,
      timestamp: new Date().toISOString(),
      synthetic: false,
      ...sample,
    });
    console.error(`[${idx + 1}/${runQueries.length}] ${query.id} ${sample.outcome} http=${sample.httpStatus ?? 'none'} durationMs=${sample.durationMs} results=${sample.resultCount} creditsUsed=${sample.creditsUsed ?? 'n/a'} creditsRemaining=${sample.creditsRemaining ?? 'n/a'} cache=${sample.cache ?? 'null'}`);
    if (idx < runQueries.length - 1 && args.delayMs > 0) {
      await new Promise((resolve) => setTimeout(resolve, args.delayMs));
    }
  }
  const accountAfter = await getAccountSnapshot({ apiKey, baseUrl: DEFAULT_BASE_URL, timeoutMs: args.timeoutMs });
  const credits = summarizeCreditHeaders(samples);
  const actualCredits = credits.allSettled ? credits.sumObserved : null;
  return {
    samples,
    startedAt,
    finishedAt: new Date().toISOString(),
    accountBefore,
    accountAfter,
    actualCredits,
    actualCreditsSource: actualCredits === null ? null : 'settled_response_headers',
  };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    console.log(usage());
    return;
  }
  if (!['fixture', 'live'].includes(args.mode)) throw new Error(usage());
  if (!args.queries || !args.out) throw new Error('--queries and --out are required');
  const queriesRaw = await fs.readFile(args.queries, 'utf8');
  const queries = JSON.parse(queriesRaw);
  if (!Array.isArray(queries) || queries.length === 0) throw new Error('Queries file must be a non-empty JSON array');
  const queriesHash = crypto.createHash('sha256').update(queriesRaw).digest('hex');

  await fs.mkdir(args.out, { recursive: true });
  const result = args.mode === 'fixture'
    ? await runFixture(args, queries, queriesHash)
    : await runLive(args, queries, queriesHash);

  const summary = createSummary({
    mode: args.mode,
    synthetic: args.mode === 'fixture',
    startedAt: result.startedAt,
    finishedAt: result.finishedAt,
    config: DEFAULT_CONFIG,
    maxRequests: args.maxRequests,
    samples: result.samples,
    queriesHash,
    actualCredits: result.actualCredits ?? null,
    actualCreditsSource: result.actualCreditsSource ?? null,
    accountBefore: result.accountBefore ?? null,
    accountAfter: result.accountAfter ?? null,
  });
  const plan = {
    mode: args.mode,
    synthetic: args.mode === 'fixture',
    queriesFile: path.basename(args.queries),
    queriesSha256: queriesHash,
    queryCount: queries.length,
    maxRequests: args.maxRequests,
    timeoutMs: args.timeoutMs,
    delayMs: args.delayMs,
    endpoint: `${DEFAULT_BASE_URL}/v1/search`,
    defaultConfig: DEFAULT_CONFIG,
    hardLiveCap: HARD_LIVE_CAP,
  };

  await fs.writeFile(path.join(args.out, 'plan.json'), JSON.stringify(plan, null, 2));
  await fs.writeFile(path.join(args.out, 'samples.jsonl'), result.samples.map((s) => JSON.stringify(s)).join('\n') + '\n');
  await fs.writeFile(path.join(args.out, 'summary.json'), JSON.stringify(summary, null, 2));
  await fs.writeFile(path.join(args.out, 'summary.md'), markdownSummary(summary));
  console.log(`Wrote ${result.samples.length} samples to ${path.resolve(args.out)}`);
  console.log(JSON.stringify({ attempted: summary.stats.attempted, nonempty: summary.stats.nonempty, validEmpty: summary.stats.validEmpty, failed: summary.stats.failed, cache: summary.stats.cache, credits: summary.credits, accountAvailable: [summary.account.before?.credits?.available ?? null, summary.account.after?.credits?.available ?? null], latency: summary.stats.latency.schemaValidUncached, cost: summary.cost }, null, 2));
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((error) => {
    console.error(`serp-bench error: ${error.message}`);
    process.exitCode = 1;
  });
}

export { computeCost };
