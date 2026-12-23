/**
 * Minimal Serqo Search API adapter for the benchmark harness.
 *
 * The adapter performs exactly one HTTP attempt per call. It never retries,
 * logs API keys, or bypasses cache controls; the caller must enforce request
 * caps and explicit live confirmation.
 */

import { performance } from 'node:perf_hooks';
import { classifyResponse } from './classify.mjs';

export const DEFAULT_BASE_URL = 'https://api.serqo.io';

/**
 * Parse a non-negative integer response header such as x-credits-used.
 *
 * @param {string|null|undefined} value Raw header value.
 * @returns {number|null} Integer value, or null if absent/invalid.
 */
export function parseCreditHeader(value) {
  if (value === null || value === undefined || value === '') return null;
  const number = Number(value);
  return Number.isInteger(number) && number >= 0 ? number : null;
}

/**
 * Build the request body for one standard search attempt.
 *
 * @param {object} query Preset query object with at least `q`.
 * @param {object} config Search configuration (engine/type/gl/hl/device/mode).
 * @returns {object} JSON request body.
 */
export function buildSearchBody(query, config) {
  return {
    q: query.q,
    engine: config.engine,
    type: config.type,
    gl: config.gl,
    hl: config.hl,
    device: config.device,
    mode: config.mode,
  };
}

/**
 * Send one search request and classify the response without throwing on HTTP
 * or network failures. This ensures failed attempts stay in the denominator.
 *
 * @param {object} input
 * @param {string} input.apiKey API key; only sent in the header.
 * @param {object} input.query Query fixture item.
 * @param {object} input.config Search config.
 * @param {string} [input.baseUrl] API base URL.
 * @param {number} [input.timeoutMs] Request timeout in ms.
 * @param {typeof fetch} [input.fetchImpl] Injected fetch implementation for tests.
 * @returns {Promise<object>} Sample with classification and non-secret metadata.
 */
export async function searchOnce({ apiKey, query, config, baseUrl = DEFAULT_BASE_URL, timeoutMs = 15000, fetchImpl = fetch }) {
  const started = performance.now();
  let httpStatus = null;
  let bodyText = null;
  let networkError = null;
  let networkMessage = null;
  let creditsUsed = null;
  let creditsRemaining = null;

  try {
    const response = await fetchImpl(`${baseUrl}/v1/search`, {
      method: 'POST',
      headers: {
        'x-api-key': apiKey,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(buildSearchBody(query, config)),
      signal: AbortSignal.timeout(timeoutMs),
    });
    httpStatus = response.status;
    creditsUsed = parseCreditHeader(response.headers.get('x-credits-used'));
    creditsRemaining = parseCreditHeader(response.headers.get('x-credits-remaining'));
    bodyText = await response.text();
  } catch (error) {
    const name = error && typeof error === 'object' ? error.name : '';
    if (name === 'TimeoutError' || name === 'AbortError') {
      networkError = 'TIMEOUT';
      networkMessage = `request exceeded ${timeoutMs} ms timeout`;
    } else {
      networkError = 'NETWORK_ERROR';
      networkMessage = error instanceof Error ? error.message : String(error);
    }
  }

  const durationMs = performance.now() - started;
  const classified = classifyResponse({ httpStatus, bodyText, durationMs, networkError, networkMessage });
  let elapsedMs = null;
  if (httpStatus !== null && bodyText) {
    try {
      const payload = JSON.parse(bodyText);
      if (payload?.data?.meta && typeof payload.data.meta.elapsedMs === 'number') {
        elapsedMs = payload.data.meta.elapsedMs;
      }
    } catch {
      // Classification already records parse failures; server elapsed is optional.
    }
  }

  return {
    query: query.q,
    queryId: query.id ?? null,
    requested: {
      engine: config.engine,
      type: config.type,
      gl: config.gl,
      hl: config.hl,
      device: config.device,
      mode: config.mode,
    },
    ...classified,
    serverElapsedMs: elapsedMs,
    creditsUsed,
    creditsRemaining,
    rawBody: bodyText,
  };
}

/**
 * Read a minimal, non-sensitive account/credit snapshot from GET /v1/me.
 *
 * Returns null on transport/HTTP/shape errors so a benchmark can still report
 * search attempts while marking the account snapshot unavailable.
 *
 * @param {object} input
 * @param {string} input.apiKey API key for x-api-key header.
 * @param {string} [input.baseUrl] API base URL.
 * @param {number} [input.timeoutMs] Request timeout in milliseconds.
 * @param {typeof fetch} [input.fetchImpl] Injected fetch implementation.
 * @returns {Promise<object>} Snapshot with ok flag and non-sensitive fields.
 */
export async function getAccountSnapshot({ apiKey, baseUrl = DEFAULT_BASE_URL, timeoutMs = 15000, fetchImpl = fetch }) {
  try {
    const response = await fetchImpl(`${baseUrl}/v1/me`, {
      method: 'GET',
      headers: { 'x-api-key': apiKey },
      signal: AbortSignal.timeout(timeoutMs),
    });
    const text = await response.text();
    let payload = null;
    try { payload = JSON.parse(text); } catch { payload = null; }
    if (!response.ok || payload?.success !== true || !payload.data) {
      return {
        ok: false,
        httpStatus: response.status,
        errorCode: payload?.error?.code ?? `HTTP_${response.status}`,
        updatedAt: null,
        plan: null,
        credits: null,
        limits: null,
      };
    }
    const data = payload.data;
    const credits = data.credits && typeof data.credits === 'object' ? data.credits : {};
    const limits = data.limits && typeof data.limits === 'object' ? data.limits : {};
    return {
      ok: true,
      httpStatus: response.status,
      errorCode: null,
      updatedAt: typeof data.updatedAt === 'string' ? data.updatedAt : null,
      plan: data.plan && typeof data.plan === 'object'
        ? {
          id: data.plan.id ?? null,
          name: data.plan.name ?? null,
          status: data.plan.status ?? null,
        }
        : null,
      credits: {
        available: Number.isInteger(credits.available) ? credits.available : null,
        reserved: Number.isInteger(credits.reserved) ? credits.reserved : null,
        subscriptionRemaining: Number.isInteger(credits.subscription?.remaining) ? credits.subscription.remaining : null,
        purchasedRemaining: Number.isInteger(credits.purchased?.remaining) ? credits.purchased.remaining : null,
      },
      limits: {
        requestsPerSecond: Number.isInteger(limits.requestsPerSecond) ? limits.requestsPerSecond : null,
        maxConcurrency: Number.isInteger(limits.maxConcurrency) ? limits.maxConcurrency : null,
      },
    };
  } catch (error) {
    return {
      ok: false,
      httpStatus: null,
      errorCode: error?.name === 'TimeoutError' || error?.name === 'AbortError' ? 'TIMEOUT' : 'NETWORK_ERROR',
      updatedAt: null,
      plan: null,
      credits: null,
      limits: null,
    };
  }
}
