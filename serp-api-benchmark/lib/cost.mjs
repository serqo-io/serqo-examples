/**
 * Cost arithmetic for a benchmark run.
 *
 * Actual charges are only reported when an explicit credits value from the
 * account console/billing record is supplied. Otherwise this module reports a
 * list-price-equivalent estimate and labels it clearly as not observed billing.
 */

/**
 * Estimate credits from documented public rules for standard live searches.
 *
 * Conservative assumption for this harness: each schema-valid, uncached
 * search costs 1 credit; cache hits and failed requests cost 0. This is a
 * list-price estimate, not a measured account deduction.
 *
 * @param {{schemaValid: number, schemaValidUncached?: number, cacheHit?: number}} summary
 * @returns {number} Estimated credits consumed under the standard-search rule.
 */
export function estimateStandardCredits(summary) {
  const schemaValid = summary.schemaValid ?? 0;
  const cacheHit = summary.cacheHit ?? 0;
  const uncached = typeof summary.schemaValidUncached === 'number'
    ? summary.schemaValidUncached
    : Math.max(0, schemaValid - cacheHit);
  return uncached;
}

/**
 * Compute observed or estimated cost per 1,000 nonempty responses.
 *
 * @param {object} input
 * @param {number} input.schemaValid Schema-valid responses.
 * @param {number} input.nonempty Nonempty responses.
 * @param {number} [input.schemaValidUncached] Schema-valid and not marked cache hit.
 * @param {number} [input.cacheHit] Cache-hit count.
 * @param {number|null} [input.actualCredits] Credits observed in billing console, if available.
 * @returns {object} Cost fields with explicit measurement status.
 */
export function computeCost({
  schemaValid,
  nonempty,
  schemaValidUncached,
  cacheHit,
  actualCredits = null,
  actualCreditsSource = 'billing_console_or_statement',
}) {
  const estimatedCredits = estimateStandardCredits({ schemaValid, schemaValidUncached, cacheHit });
  const costPer1000Nonempty = (credits) => (nonempty > 0 && credits !== null
    ? (credits / nonempty) * 1000
    : null);

  const hasActual = typeof actualCredits === 'number' && Number.isFinite(actualCredits);
  return {
    basis: hasActual ? `observed_${actualCreditsSource}` : 'list_price_equivalent_not_observed_billing',
    actualCredits: hasActual ? actualCredits : null,
    actualCreditsSource: hasActual ? actualCreditsSource : null,
    actualCreditsPer1000Nonempty: hasActual ? costPer1000Nonempty(actualCredits) : null,
    estimatedCreditsAtStandardListRule: estimatedCredits,
    estimatedCreditsPer1000Nonempty: costPer1000Nonempty(estimatedCredits),
    note: hasActual
      ? `actual credits from ${actualCreditsSource}`
      : 'NOT an observed bill; assumes 1 credit per schema-valid uncached standard search and 0 for cache hits/failures',
  };
}
