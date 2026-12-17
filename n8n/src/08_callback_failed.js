// Report a failure to the backend with an error code. Secrets are scrubbed from the message.
const ctx = requestContext();
const item = $input.first().json;
const node = typeof $prevNode !== 'undefined' ? $prevNode.name : 'unknown';

// Use the provider's own error message when the HTTP node wraps it in JSON.
function providerMessage(text) {
  const m = String(text).match(/^(\d{3}) - ([\s\S]*)$/);
  if (!m) return null;
  let body = m[2];
  try {
    for (let i = 0; i < 2 && typeof body === 'string'; i++) body = JSON.parse(body);
  } catch (e) {
    return null;
  }
  const msg = body && ((body.error && body.error.message) || body.message);
  return msg ? `HTTP ${m[1]}: ${msg}` : null;
}

let raw = item.error
  ? (typeof item.error === 'string' ? item.error : item.error.message || JSON.stringify(item.error))
  : item.message || 'Unknown workflow error';
raw = providerMessage(raw) || raw;
let message = String(raw)
  .replace(/(key|token|secret|authorization)[=:]\s*[^\s&"']+/gi, '$1=[REDACTED]')
  .replace(/AIza[0-9A-Za-z_-]{20,}/g, '[REDACTED]')
  .replace(/sk-[0-9A-Za-z_-]{16,}/g, '[REDACTED]')
  .replace(/\s*\[line \d+(, for item \d+)?\]\s*$/, '')
  .slice(0, 900);

let code = (message.match(/^([A-Z][A-Z0-9_]{3,}):/) || [])[1];
if (code) message = message.slice(code.length + 1).trim(); // code is reported separately
else {
  if (node === 'Research public websites') code = 'RESEARCH_FAILED';
  else if (/^LLM: /.test(node)) code = 'LLM_API_ERROR';
  else if (node === 'Parse & ground LLM output') code = 'LLM_OUTPUT_INVALID';
  else if (node === 'Build LLM request') code = 'LLM_CONFIG_ERROR';
  else if (node === 'LLM provider') code = 'LLM_CONFIG_ERROR';
  else code = 'WORKFLOW_ERROR';
}
if (code === 'LLM_API_ERROR') {
  const details = item.error && (item.error.description || item.error.httpCode);
  if (details) message = `${message} (${String(details).slice(0, 300)})`;
}

const result = await sendCallback(ctx, 'failed', { error: { code, message, node } });
return [{ json: { callback: result, reported: { code, node } } }];
