// Shared helper: send an HMAC-signed callback to the backend.
const crypto = require('crypto');
const HTTP = this.helpers;

async function sendCallback(ctx, event, extra = {}, { attempts = 3, bestEffort = false } = {}) {
  const payload = {
    analysis_id: ctx.analysis_id,
    run_id: ctx.run_id,
    execution_id: String($execution.id),
    event,
    ...extra,
  };
  const body = JSON.stringify(payload);
  const ts = Math.floor(Date.now() / 1000).toString();
  const signature = crypto.createHmac('sha256', $env.CA_CALLBACK_SECRET).update(`${ts}.${body}`).digest('hex');
  const url = String($env.CA_BACKEND_BASE_URL || '').replace(/\/$/, '') + (ctx.callback_path || '/internal/n8n/callback');
  let lastError = null;
  for (let i = 0; i < attempts; i++) {
    try {
      const res = await HTTP.httpRequest({
        method: 'POST',
        url,
        body,
        json: false,
        headers: { 'content-type': 'application/json', 'x-timestamp': ts, 'x-signature': signature },
        timeout: 20000,
        returnFullResponse: true,
      });
      return { delivered: true, status: res.statusCode };
    } catch (e) {
      lastError = e;
      const status = e && (e.httpCode || (e.response && e.response.status));
      if (status && Number(status) >= 400 && Number(status) < 500) break; // rejected: do not retry
      await new Promise((r) => setTimeout(r, 1000 * (i + 1)));
    }
  }
  const msg = `Callback '${event}' to backend failed: ${lastError && lastError.message}`;
  if (bestEffort) return { delivered: false, error: msg };
  throw new Error(msg);
}

function requestContext() {
  return $('Verify signature & validate').first().json.request;
}
