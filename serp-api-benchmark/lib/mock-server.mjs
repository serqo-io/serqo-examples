/**
 * Local mock HTTP server used by offline tests and fixture runs.
 *
 * Each route returns a preset status/body/body delay from a fixture manifest.
 * The server listens on 127.0.0.1 only and never contacts external networks.
 */

import http from 'node:http';

/**
 * Start a fixture server that responds in sequence.
 *
 * @param {Array<{status: number, body: string, delayMs?: number}>} responses
 * @returns {Promise<{baseUrl: string, close: () => Promise<void>, requests: Array<object>}>}
 */
export async function startMockServer(responses) {
  const requests = [];
  let index = 0;
  const server = http.createServer((req, res) => {
    let body = '';
    req.on('data', (chunk) => { body += chunk; });
    req.on('end', () => {
      requests.push({ method: req.method, url: req.url, headers: req.headers, body });
      const fixture = responses[Math.min(index, responses.length - 1)] || { status: 404, body: '{}' };
      index += 1;
      const send = () => {
        if (res.destroyed) return;
        res.writeHead(fixture.status, { 'Content-Type': 'application/json', ...(fixture.headers || {}) });
        res.end(fixture.body);
      };
      if (fixture.delayMs) setTimeout(send, fixture.delayMs);
      else send();
    });
  });

  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const address = server.address();
  const baseUrl = `http://127.0.0.1:${address.port}`;
  return {
    baseUrl,
    requests,
    close: () => new Promise((resolve) => server.close(resolve)),
  };
}
