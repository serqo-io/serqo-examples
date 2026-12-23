import test from 'node:test';
import assert from 'node:assert/strict';
import { percentileNearestRank, summarizeLatency, summarizeSamples } from '../lib/stats.mjs';

test('nearest-rank p50 and p95 match hand calculation', () => {
  const twenty = Array.from({ length: 20 }, (_, i) => i + 1);
  assert.equal(percentileNearestRank(twenty, 50), 10);
  assert.equal(percentileNearestRank(twenty, 95), 19);
  const fifty = Array.from({ length: 50 }, (_, i) => i + 1);
  assert.equal(percentileNearestRank(fifty, 95), 48);
  assert.equal(percentileNearestRank([], 50), null);
});

test('percentile rejects invalid p', () => {
  assert.throws(() => percentileNearestRank([1, 2], 101), RangeError);
});

test('small samples suppress median and p95 according to thresholds', () => {
  const nineteen = Array.from({ length: 19 }, (_, i) => i + 1);
  const s19 = summarizeLatency(nineteen);
  assert.equal(s19.medianMs, null);
  assert.equal(s19.p95Ms, null);
  const twenty = Array.from({ length: 20 }, (_, i) => i + 1);
  const s20 = summarizeLatency(twenty);
  assert.equal(s20.medianMs, 10);
  assert.equal(s20.p95Ms, null);
  const fifty = Array.from({ length: 50 }, (_, i) => i + 1);
  assert.equal(summarizeLatency(fifty).p95Ms, 48);
});

test('sample summary separates outcomes and excludes cache hits from uncached latency', () => {
  const samples = [
    { outcome: 'nonempty', http2xx: true, schemaValid: true, cache: 'miss', durationMs: 100, completeness: { itemsChecked: 2, completeItems: 2, completePage: true } },
    { outcome: 'valid_empty', http2xx: true, schemaValid: true, cache: 'miss', durationMs: 200, completeness: { itemsChecked: 0, completeItems: 0, completePage: null } },
    { outcome: 'nonempty', http2xx: true, schemaValid: true, cache: 'hit', durationMs: 5, completeness: { itemsChecked: 2, completeItems: 1, completePage: false } },
    { outcome: 'failed', http2xx: false, schemaValid: false, cache: null, durationMs: 500, completeness: { itemsChecked: 0, completeItems: 0, completePage: null } },
  ];
  const s = summarizeSamples(samples);
  assert.equal(s.attempted, 4);
  assert.equal(s.schemaValid, 3);
  assert.equal(s.nonempty, 2);
  assert.equal(s.validEmpty, 1);
  assert.equal(s.failed, 1);
  assert.deepEqual(s.cache, { hit: 1, miss: 2, unknown: 1 });
  assert.equal(s.latency.schemaValidUncached.count, 2);
  assert.equal(s.latency.nonemptyUncached.count, 1);
  assert.equal(s.latency.failed.count, 1);
  assert.equal(s.completeness.nonemptyPages, 2);
  assert.equal(s.completeness.completeNonemptyPages, 1);
  assert.equal(s.completeness.itemsChecked, 4);
  assert.equal(s.completeness.completeItems, 3);
});
