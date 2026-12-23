import test from 'node:test';
import assert from 'node:assert/strict';
import { classifyResponse, isSchemaValidPayload, checkCompleteness, readCacheStatus } from '../lib/classify.mjs';

function payload(results = []) {
  return {
    success: true,
    requestId: 'req_test',
    data: {
      engine: 'google',
      type: 'web',
      query: { q: 'test query', gl: 'us', hl: 'en' },
      searchInformation: { totalResults: results.length, timeTakenSeconds: 0.2 },
      results,
      features: {},
      pagination: { page: 1, start: 0, hasNext: false, nextStart: null, nextCursor: null },
      meta: { elapsedMs: 200 },
    },
    meta: { cache: 'miss' },
  };
}

const completeResults = [
  { position: 1, title: 'Example result', url: 'https://example.test/a', snippet: 'First snippet', domain: 'example.test' },
  { position: 2, title: 'Second result', url: 'https://example.test/b', snippet: 'Second snippet', domain: 'example.test' },
];

test('nonempty complete response is schema-valid and counts both result items', () => {
  const result = classifyResponse({ httpStatus: 200, bodyText: JSON.stringify(payload(completeResults)), durationMs: 123.456 });
  assert.equal(result.outcome, 'nonempty');
  assert.equal(result.schemaValid, true);
  assert.equal(result.http2xx, true);
  assert.equal(result.resultCount, 2);
  assert.equal(result.durationMs, 123.456);
  assert.deepEqual(result.completeness, { itemsChecked: 2, completeItems: 2, completePage: true });
});

test('valid empty response is not a failure', () => {
  const result = classifyResponse({ httpStatus: 200, bodyText: JSON.stringify(payload([])), durationMs: 100 });
  assert.equal(result.outcome, 'valid_empty');
  assert.equal(result.schemaValid, true);
  assert.equal(result.resultCount, 0);
});

test('HTTP 200 with success:false is a failure even though HTTP status is 200', () => {
  const body = JSON.stringify({ success: false, requestId: 'req_test', error: { code: 'UPSTREAM_ERROR', message: 'Example', retryable: true, retryAfterMs: 250 } });
  const result = classifyResponse({ httpStatus: 200, bodyText: body, durationMs: 80 });
  assert.equal(result.outcome, 'failed');
  assert.equal(result.schemaValid, false);
  assert.equal(result.http2xx, true);
  assert.equal(result.errorCode, 'UPSTREAM_ERROR');
  assert.equal(result.retryable, true);
  assert.equal(result.retryAfterMs, 250);
});

test('HTTP 422 is classified as failed and retains status', () => {
  const body = JSON.stringify({ success: false, error: { code: 'INVALID_PARAMETERS', message: 'Unsupported device', retryable: false } });
  const result = classifyResponse({ httpStatus: 422, bodyText: body, durationMs: 30 });
  assert.equal(result.outcome, 'failed');
  assert.equal(result.errorCode, 'INVALID_PARAMETERS');
  assert.equal(result.httpStatus, 422);
});

test('HTTP 429 keeps retryAfterMs from the error envelope', () => {
  const body = JSON.stringify({ success: false, error: { code: 'RATE_LIMITED', message: 'Slow down', retryable: true, retryAfterMs: 1200 } });
  const result = classifyResponse({ httpStatus: 429, bodyText: body, durationMs: 30 });
  assert.equal(result.outcome, 'failed');
  assert.equal(result.retryAfterMs, 1200);
  assert.equal(result.retryable, true);
});

test('HTTP 504 is failed with the JSON error code', () => {
  const body = JSON.stringify({ success: false, error: { code: 'TIMEOUT', message: 'Gateway timeout', retryable: true } });
  const result = classifyResponse({ httpStatus: 504, bodyText: body, durationMs: 15000 });
  assert.equal(result.outcome, 'failed');
  assert.equal(result.errorCode, 'TIMEOUT');
});

test('malformed JSON is failed and flagged', () => {
  const result = classifyResponse({ httpStatus: 200, bodyText: 'not-json', durationMs: 40 });
  assert.equal(result.outcome, 'failed');
  assert.equal(result.errorCode, 'INVALID_JSON');
  assert.equal(result.jsonParseError, true);
});

test('incomplete result fields lower completeness without changing outcome', () => {
  const results = [completeResults[0], { ...completeResults[1], snippet: '' }];
  const result = classifyResponse({ httpStatus: 200, bodyText: JSON.stringify(payload(results)), durationMs: 50 });
  assert.equal(result.outcome, 'nonempty');
  assert.deepEqual(result.completeness, { itemsChecked: 2, completeItems: 1, completePage: false });
});

test('cache hit metadata is retained', () => {
  const body = payload(completeResults);
  body.meta.cache = 'hit';
  const result = classifyResponse({ httpStatus: 200, bodyText: JSON.stringify(body), durationMs: 10 });
  assert.equal(result.cache, 'hit');
  assert.equal(readCacheStatus(body), 'hit');
});

test('timeout/network failures have null status and preserved duration', () => {
  const result = classifyResponse({ httpStatus: null, bodyText: null, durationMs: 15000, networkError: 'TIMEOUT', networkMessage: 'request exceeded timeout' });
  assert.equal(result.outcome, 'failed');
  assert.equal(result.errorCode, 'TIMEOUT');
  assert.equal(result.httpStatus, null);
  assert.equal(result.durationMs, 15000);
});

test('schema validation rejects missing required shapes', () => {
  assert.equal(isSchemaValidPayload({ success: true, data: {} }), false);
  assert.equal(isSchemaValidPayload({ success: true, data: { engine: 'google', type: 'web', results: [], pagination: {}, meta: {} } }), true);
  assert.deepEqual(checkCompleteness([]), { itemsChecked: 0, completeItems: 0, completePage: null });
});
