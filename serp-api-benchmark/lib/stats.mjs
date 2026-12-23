/**
 * Small statistics helpers for benchmark summaries.
 *
 * Percentiles use the nearest-rank method and refuse to present median/p95
 * values when the configured minimum sample count is not met. This keeps
 * small pilot runs from being mistaken for stable performance estimates.
 */

/**
 * Nearest-rank percentile on a numeric array.
 *
 * @param {number[]} values Observed values.
 * @param {number} p Percentile in [0, 100].
 * @returns {number|null} Nearest-rank value, or null for an empty input.
 */
export function percentileNearestRank(values, p) {
  if (!Array.isArray(values) || values.length === 0) return null;
  if (typeof p !== 'number' || Number.isNaN(p) || p < 0 || p > 100) {
    throw new RangeError('p must be a number between 0 and 100');
  }
  const sorted = [...values].sort((a, b) => a - b);
  const rank = Math.max(1, Math.ceil((p / 100) * sorted.length));
  return sorted[Math.min(sorted.length, rank) - 1];
}

/**
 * Summarize latency values with explicit sample thresholds.
 *
 * @param {number[]} values Latency values in ms.
 * @param {{medianMin?: number, p95Min?: number}} [thresholds]
 * @returns {object} Summary with count, min, max, and threshold-gated p50/p95.
 */
export function summarizeLatency(values, thresholds = {}) {
  const medianMin = thresholds.medianMin ?? 20;
  const p95Min = thresholds.p95Min ?? 50;
  const clean = (values || []).filter((v) => typeof v === 'number' && Number.isFinite(v));
  const count = clean.length;
  const sorted = [...clean].sort((a, b) => a - b);
  return {
    count,
    minMs: count ? sorted[0] : null,
    maxMs: count ? sorted[count - 1] : null,
    medianMs: count >= medianMin ? percentileNearestRank(sorted, 50) : null,
    p95Ms: count >= p95Min ? percentileNearestRank(sorted, 95) : null,
    thresholds: { medianMin, p95Min },
    note: count < p95Min
      ? `p95 suppressed: ${count} samples is below the ${p95Min}-sample threshold`
      : `p95 reported with ${count} samples using nearest-rank`,
  };
}

/**
 * Summarize all classified samples for a run.
 *
 * @param {Array<object>} samples Classified sample records.
 * @returns {object} Counts, completeness, cache split, and latency summaries.
 */
export function summarizeSamples(samples) {
  const total = samples.length;
  let http2xx = 0;
  let schemaValid = 0;
  let nonempty = 0;
  let validEmpty = 0;
  let failed = 0;
  let cacheHit = 0;
  let cacheMiss = 0;
  let cacheUnknown = 0;
  let completeItems = 0;
  let itemsChecked = 0;
  let nonemptyPages = 0;
  let completeNonemptyPages = 0;
  const latencies = {
    schemaValidUncached: [],
    nonemptyUncached: [],
    validEmptyUncached: [],
    failed: [],
  };

  for (const sample of samples) {
    if (sample.http2xx) http2xx += 1;
    if (sample.schemaValid) schemaValid += 1;
    if (sample.outcome === 'nonempty') {
      nonempty += 1;
      nonemptyPages += 1;
      if (sample.completeness?.completePage) completeNonemptyPages += 1;
      if (sample.completeness) {
        completeItems += sample.completeness.completeItems || 0;
        itemsChecked += sample.completeness.itemsChecked || 0;
      }
    } else if (sample.outcome === 'valid_empty') {
      validEmpty += 1;
    } else {
      failed += 1;
    }

    if (sample.cache === 'hit') cacheHit += 1;
    else if (sample.cache === 'miss') cacheMiss += 1;
    else cacheUnknown += 1;

    if (sample.outcome === 'failed') {
      latencies.failed.push(sample.durationMs);
    } else {
      // Uncached responses are kept separate from cache hits so cache timing is
      // never mixed into live-request latency statements.
      if (sample.cache !== 'hit') {
        latencies.schemaValidUncached.push(sample.durationMs);
        if (sample.outcome === 'nonempty') latencies.nonemptyUncached.push(sample.durationMs);
        else latencies.validEmptyUncached.push(sample.durationMs);
      }
    }
  }

  return {
    attempted: total,
    http2xx,
    schemaValid,
    nonempty,
    validEmpty,
    failed,
    schemaValidRate: total ? schemaValid / total : null,
    nonemptyRate: total ? nonempty / total : null,
    validEmptyRate: total ? validEmpty / total : null,
    cache: { hit: cacheHit, miss: cacheMiss, unknown: cacheUnknown },
    completeness: {
      nonemptyPages,
      completeNonemptyPages,
      completePagesRate: nonemptyPages ? completeNonemptyPages / nonemptyPages : null,
      itemsChecked,
      completeItems,
      completeItemsRate: itemsChecked ? completeItems / itemsChecked : null,
      definition: 'all result items on a nonempty page have non-empty title, url, and snippet strings',
    },
    latency: {
      schemaValidUncached: summarizeLatency(latencies.schemaValidUncached),
      nonemptyUncached: summarizeLatency(latencies.nonemptyUncached),
      validEmptyUncached: summarizeLatency(latencies.validEmptyUncached),
      failed: summarizeLatency(latencies.failed),
    },
    latencyDefinition: 'client-observed duration from request start to full body; cache hits excluded from schemaValidUncached',
  };
}
