import test from 'node:test';
import assert from 'node:assert/strict';
import { startMockServer } from '../lib/mock-server.mjs';
import { searchOnce, getAccountSnapshot, parseCreditHeader, buildSearchBody, DEFAULT_BASE_URL } from '../lib/serqo-adapter.mjs';

function responseBody(results) {
  return JSON.stringify({
    success: true,
    requestId: 'req_mock',
    data: {
      engine: 'google',
      type: 'web',
      query: { q: 'fixture query', gl: 'us', hl: 'en' },
      searchInformation: { totalResults: results.length, timeTakenSeconds: 0.12 },
      results,
      features: {},
      pagination: { page: 1, start: 0, hasNext: false, nextStart: null, nextCursor: null },
      meta: { elapsedMs: 120 },
    },
    meta: { cache: 'miss' },
  });
}

const config = { engine: 'google', type: 'web', gl: 'us', hl: 'en', device: 'desktop', mode: 'auto' };
const okResults = [{ position: 1, title: 'Example', url: 'https://example.test', snippet: 'Snippet' }];

test('adapter sends the expected body/header and classifies responses', async () => {
  const server = await startMockServer([
    { status: 200, headers: { 'x-credits-used': '1', 'x-credits-remaining': '99' }, body: responseBody(okResults) },
    { status: 429, headers: { 'x-credits-used': '0', 'x-credits-remaining': '99' }, body: JSON.stringify({ success: false, error: { code: 'RATE_LIMITED', message: 'slow down', retryable: true, retryAfterMs: 500 } }) },
    { status: 200, body: JSON.stringify({ success: false, error: { code: 'BUSINESS_ERROR', message: 'failed', retryable: false } }) },
  ]);
  try {
    const ok = await searchOnce({ apiKey: 'test-key-not-real', query: { id: 'Q1', q: 'fixture query' }, config, baseUrl: server.baseUrl, timeoutMs: 1000 });
    assert.equal(ok.outcome, 'nonempty');
    assert.equal(ok.serverElapsedMs, 120);
    assert.equal(ok.creditsUsed, 1);
    assert.equal(ok.creditsRemaining, 99);
    assert.match(ok.rawBody, /fixture query/);
    const first = server.requests[0];
    assert.equal(first.method, 'POST');
    assert.equal(first.url, '/v1/search');
    assert.equal(first.headers['x-api-key'], 'test-key-not-real');
    assert.deepEqual(JSON.parse(first.body), { q: 'fixture query', ...config });

    const limited = await searchOnce({ apiKey: 'test-key-not-real', query: { id: 'Q2', q: 'fixture query' }, config, baseUrl: server.baseUrl, timeoutMs: 1000 });
    assert.equal(limited.outcome, 'failed');
    assert.equal(limited.retryAfterMs, 500);
    assert.equal(limited.creditsUsed, 0);
    assert.equal(limited.creditsRemaining, 99);

    const business = await searchOnce({ apiKey: 'test-key-not-real', query: { id: 'Q3', q: 'fixture query' }, config, baseUrl: server.baseUrl, timeoutMs: 1000 });
    assert.equal(business.outcome, 'failed');
    assert.equal(business.errorCode, 'BUSINESS_ERROR');
    assert.equal(server.requests.length, 3, 'adapter must perform exactly one attempt per call');
  } finally {
    await server.close();
  }
});

test('adapter timeout is a failed sample and does not throw', async () => {
  const server = await startMockServer([{ status: 200, body: responseBody(okResults), delayMs: 150 }]);
  try {
    const result = await searchOnce({ apiKey: 'test-key-not-real', query: { id: 'Q1', q: 'fixture query' }, config, baseUrl: server.baseUrl, timeoutMs: 25 });
    assert.equal(result.outcome, 'failed');
    assert.equal(result.errorCode, 'TIMEOUT');
    assert.equal(result.httpStatus, null);
    assert.equal(server.requests.length, 1);
  } finally {
    await server.close();
  }
});

test('default endpoint and request body use only documented standard fields', () => {
  assert.equal(DEFAULT_BASE_URL, 'https://api.serqo.io');
  assert.deepEqual(buildSearchBody({ q: 'abc' }, config), { q: 'abc', engine: 'google', type: 'web', gl: 'us', hl: 'en', device: 'desktop', mode: 'auto' });
  assert.equal(parseCreditHeader('0'), 0);
  assert.equal(parseCreditHeader('12'), 12);
  assert.equal(parseCreditHeader('-1'), null);
  assert.equal(parseCreditHeader('1.5'), null);
  assert.equal(parseCreditHeader(null), null);
});

test('GET /v1/me snapshot keeps only non-sensitive credit, plan, and limit fields', async () => {
  const server = await startMockServer([{
    status: 200,
    headers: { 'cache-control': 'no-store' },
    body: JSON.stringify({
      success: true,
      requestId: 'req_me_test',
      data: {
        account: { id: 'acct_private' },
        key: { id: 'key_private', prefix: 'secretprefix' },
        plan: { id: 'scale', name: 'Scale', status: 'active' },
        credits: {
          available: 120,
          reserved: 3,
          subscription: { included: 1000, remaining: 20 },
          purchased: { remaining: 97 },
        },
        limits: { requestsPerSecond: 100, maxConcurrency: 200 },
        updatedAt: '2026-12-23T08:00:00.000Z',
      },
    }),
  }]);
  try {
    const snapshot = await getAccountSnapshot({ apiKey: 'test-key-not-real', baseUrl: server.baseUrl, timeoutMs: 1000 });
    assert.equal(snapshot.ok, true);
    assert.equal(snapshot.credits.available, 120);
    assert.equal(snapshot.plan.name, 'Scale');
    assert.equal(snapshot.limits.requestsPerSecond, 100);
    assert.equal(server.requests[0].url, '/v1/me');
    assert.equal(server.requests[0].method, 'GET');
    assert.equal(server.requests[0].headers['x-api-key'], 'test-key-not-real');
    assert.equal(JSON.stringify(snapshot).includes('acct_private'), false);
    assert.equal(JSON.stringify(snapshot).includes('secretprefix'), false);
  } finally {
    await server.close();
  }
});
