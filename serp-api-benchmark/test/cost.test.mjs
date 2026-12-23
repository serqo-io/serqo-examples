import test from 'node:test';
import assert from 'node:assert/strict';
import { estimateStandardCredits, computeCost } from '../lib/cost.mjs';

test('documented-rule estimate excludes cache hits and failures', () => {
  assert.equal(estimateStandardCredits({ schemaValid: 16, cacheHit: 1, schemaValidUncached: 15 }), 15);
  assert.equal(estimateStandardCredits({ schemaValid: 4, cacheHit: 0 }), 4);
});

test('cost per 1,000 nonempty is null when there are no nonempty responses', () => {
  const cost = computeCost({ schemaValid: 2, nonempty: 0, schemaValidUncached: 2, cacheHit: 0 });
  assert.equal(cost.actualCredits, null);
  assert.equal(cost.actualCreditsPer1000Nonempty, null);
  assert.equal(cost.estimatedCreditsPer1000Nonempty, null);
  assert.equal(cost.basis, 'list_price_equivalent_not_observed_billing');
});

test('observed credits can be supplied separately from list-price arithmetic', () => {
  const cost = computeCost({ schemaValid: 20, nonempty: 18, schemaValidUncached: 20, cacheHit: 0, actualCredits: 20 });
  assert.equal(cost.basis, 'observed_billing_console_or_statement');
  assert.equal(cost.actualCredits, 20);
  assert.equal(cost.actualCreditsPer1000Nonempty, 20 / 18 * 1000);
  assert.equal(cost.estimatedCreditsAtStandardListRule, 20);
});

test('settled response headers are reported as an observed credit source', () => {
  const cost = computeCost({ schemaValid: 20, nonempty: 20, schemaValidUncached: 20, cacheHit: 0, actualCredits: 20, actualCreditsSource: 'settled_response_headers' });
  assert.equal(cost.basis, 'observed_settled_response_headers');
  assert.equal(cost.actualCreditsSource, 'settled_response_headers');
  assert.equal(cost.actualCreditsPer1000Nonempty, 1000);
});

test('estimate uses cache-adjusted uncached count when provided', () => {
  const cost = computeCost({ schemaValid: 16, nonempty: 14, schemaValidUncached: 15, cacheHit: 1 });
  assert.equal(cost.estimatedCreditsAtStandardListRule, 15);
  assert.equal(cost.estimatedCreditsPer1000Nonempty, 15 / 14 * 1000);
  assert.match(cost.note, /NOT an observed bill/);
});
