/**
 * Response classification for one SERP API attempt.
 *
 * This module deliberately separates HTTP success, schema validity, valid empty
 * results, and failures. A 200 response with `success: true` and an empty
 * `data.results` array is a valid empty outcome, not a failed request.
 */

function nonEmptyString(value) {
  return typeof value === 'string' && value.trim().length > 0;
}

/**
 * Determine whether a parsed response has the minimum structure needed to be
 * treated as a schema-valid search response for this harness.
 *
 * @param {unknown} payload Parsed JSON payload.
 * @returns {boolean} True when the payload matches the required search envelope.
 */
export function isSchemaValidPayload(payload) {
  if (!payload || typeof payload !== 'object') return false;
  if (payload.success !== true) return false;
  const data = payload.data;
  if (!data || typeof data !== 'object') return false;
  if (typeof data.engine !== 'string' || typeof data.type !== 'string') return false;
  if (!Array.isArray(data.results)) return false;
  if (!data.pagination || typeof data.pagination !== 'object') return false;
  if (!data.meta || typeof data.meta !== 'object') return false;
  return true;
}

/**
 * Check title/url/snippet completeness for every result on a page.
 *
 * This is a field-presence check, not a ranking accuracy or relevance check.
 *
 * @param {Array<unknown>} results Result array from data.results.
 * @returns {{itemsChecked: number, completeItems: number, completePage: boolean|null}}
 */
export function checkCompleteness(results) {
  if (!Array.isArray(results)) {
    return { itemsChecked: 0, completeItems: 0, completePage: null };
  }
  if (results.length === 0) {
    return { itemsChecked: 0, completeItems: 0, completePage: null };
  }
  let completeItems = 0;
  for (const item of results) {
    if (!item || typeof item !== 'object') continue;
    if (nonEmptyString(item.title) && nonEmptyString(item.url) && nonEmptyString(item.snippet)) {
      completeItems += 1;
    }
  }
  return {
    itemsChecked: results.length,
    completeItems,
    completePage: completeItems === results.length,
  };
}

/**
 * Extract cache status from the top-level response meta field.
 *
 * @param {unknown} payload Parsed response payload.
 * @returns {'hit'|'miss'|null}
 */
export function readCacheStatus(payload) {
  const cache = payload && typeof payload === 'object' && payload.meta && typeof payload.meta === 'object'
    ? payload.meta.cache
    : null;
  if (cache === 'hit' || cache === 'miss') return cache;
  return null;
}

/**
 * Extract an error envelope from a parsed JSON payload when present.
 *
 * @param {unknown} payload Parsed response payload.
 * @param {number|null} httpStatus HTTP status code, if a response was received.
 * @returns {{code: string|null, message: string|null, retryable: boolean|null, retryAfterMs: number|null}}
 */
export function readErrorEnvelope(payload, httpStatus = null) {
  const err = payload && typeof payload === 'object' && payload.error && typeof payload.error === 'object'
    ? payload.error
    : null;
  const code = err && typeof err.code === 'string' ? err.code : null;
  const message = err && typeof err.message === 'string' ? err.message : null;
  const retryable = err && typeof err.retryable === 'boolean' ? err.retryable : null;
  const retryAfterMs = err && typeof err.retryAfterMs === 'number' ? err.retryAfterMs : null;
  return {
    code: code || (httpStatus ? `HTTP_${httpStatus}` : null),
    message,
    retryable,
    retryAfterMs,
  };
}

/**
 * Classify a single request from raw HTTP information and response text.
 *
 * Inputs come from the adapter, so this function is synchronous and easy to
 * test with fixtures. `durationMs` is always preserved for failed requests too.
 *
 * @param {object} input
 * @param {number|null} input.httpStatus HTTP status code, or null on network/timeout errors.
 * @param {string|null} input.bodyText Raw response body, if any.
 * @param {number} input.durationMs Observed request duration in milliseconds.
 * @param {string|null} [input.networkError] Error code for local network/timeout failures.
 * @param {string|null} [input.networkMessage] Optional local transport error message.
 * @returns {object} Classified sample fields.
 */
export function classifyResponse({ httpStatus, bodyText, durationMs, networkError = null, networkMessage = null }) {
  let payload = null;
  let jsonParseError = false;
  if (typeof bodyText === 'string' && bodyText.length > 0) {
    try {
      payload = JSON.parse(bodyText);
    } catch {
      jsonParseError = true;
    }
  }

  const http2xx = typeof httpStatus === 'number' && httpStatus >= 200 && httpStatus < 300;
  const schemaValid = http2xx && !jsonParseError && isSchemaValidPayload(payload);
  const results = schemaValid ? payload.data.results : [];
  const completeness = checkCompleteness(results);
  const cache = schemaValid ? readCacheStatus(payload) : null;
  const error = readErrorEnvelope(payload, httpStatus);
  const resultCount = Array.isArray(results) ? results.length : 0;

  let outcome;
  if (schemaValid && resultCount > 0) {
    outcome = 'nonempty';
  } else if (schemaValid) {
    outcome = 'valid_empty';
  } else {
    outcome = 'failed';
  }

  const errorCode = outcome === 'failed'
    ? (networkError || (jsonParseError ? 'INVALID_JSON' : (error.code || (httpStatus ? `HTTP_${httpStatus}` : 'UNKNOWN_ERROR'))))
    : null;

  return {
    durationMs: Math.round(durationMs * 1000) / 1000,
    httpStatus: httpStatus ?? null,
    outcome,
    http2xx,
    schemaValid,
    errorCode,
    errorMessage: outcome === 'failed' ? (networkMessage || error.message) : null,
    retryable: outcome === 'failed' ? error.retryable : null,
    retryAfterMs: outcome === 'failed' ? error.retryAfterMs : null,
    cache,
    resultCount,
    completeness,
    jsonParseError,
  };
}
