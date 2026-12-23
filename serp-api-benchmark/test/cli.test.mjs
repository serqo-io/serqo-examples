import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const bin = path.join(root, 'bin', 'serp-bench.mjs');

test('fixture CLI produces synthetic summary with expected counts and threshold gating', async () => {
  const out = await fs.mkdtemp(path.join(os.tmpdir(), 'serp-bench-fixture-'));
  const result = spawnSync(process.execPath, [
    bin, '--mode', 'fixture',
    '--queries', path.join(root, 'fixtures', 'queries.fixture.json'),
    '--scenarios', path.join(root, 'fixtures', 'synthetic-scenarios.json'),
    '--out', out,
  ], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  const summary = JSON.parse(await fs.readFile(path.join(out, 'summary.json'), 'utf8'));
  assert.equal(summary.synthetic, true);
  assert.equal(summary.stats.attempted, 20);
  assert.equal(summary.stats.schemaValid, 16);
  assert.equal(summary.stats.nonempty, 14);
  assert.equal(summary.stats.validEmpty, 2);
  assert.equal(summary.stats.failed, 4);
  assert.deepEqual(summary.stats.cache, { hit: 1, miss: 15, unknown: 4 });
  assert.equal(summary.stats.latency.schemaValidUncached.count, 15);
  assert.equal(summary.stats.latency.schemaValidUncached.medianMs, null);
  assert.equal(summary.stats.latency.schemaValidUncached.p95Ms, null);
  assert.equal(summary.cost.actualCredits, null);
  assert.equal(summary.cost.estimatedCreditsAtStandardListRule, 15);
  assert.equal(summary.credits.observed, 0);
  assert.equal(summary.credits.allSettled, false);
  const lines = (await fs.readFile(path.join(out, 'samples.jsonl'), 'utf8')).trim().split('\n');
  assert.equal(lines.length, 20);
  await fs.rm(out, { recursive: true, force: true });
});

test('live mode rejects requests above the hard cap before sending anything', () => {
  const result = spawnSync(process.execPath, [
    bin, '--mode', 'live', '--confirm-live',
    '--queries', path.join(root, 'fixtures', 'queries.fixture.json'),
    '--out', path.join(os.tmpdir(), 'serp-bench-never-written'),
    '--max-requests', '21',
  ], { encoding: 'utf8', env: { ...process.env, SERQO_API_KEY: 'test-key-not-real' } });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /1 to 20/);
});

test('live mode requires explicit confirmation', () => {
  const result = spawnSync(process.execPath, [
    bin, '--mode', 'live',
    '--queries', path.join(root, 'fixtures', 'queries.fixture.json'),
    '--out', path.join(os.tmpdir(), 'serp-bench-never-written'),
    '--max-requests', '1',
  ], { encoding: 'utf8', env: { ...process.env, SERQO_API_KEY: 'test-key-not-real' } });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /--confirm-live/);
});
