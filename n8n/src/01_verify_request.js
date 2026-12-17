// Verify the backend's HMAC signature (over `${timestamp}.${rawBody}`) and validate the request.
const crypto = require('crypto');
const { URL } = require('url'); // URL is not a global in the n8n task-runner sandbox
const item = $input.first();
const headers = item.json.headers || {};
const ts = String(headers['x-timestamp'] || '');
const sig = String(headers['x-signature'] || '').toLowerCase();

function reject(status, message) {
  return [{ json: { ok: false, status, message } }];
}

let raw;
try {
  raw = (await this.helpers.getBinaryDataBuffer(0, 'data')).toString('utf8');
} catch (e) {
  return reject(400, 'Missing request body');
}

const now = Math.floor(Date.now() / 1000);
if (!/^\d+$/.test(ts) || Math.abs(now - Number(ts)) > 300) return reject(401, 'Missing or expired timestamp');
const expected = crypto.createHmac('sha256', $env.CA_WEBHOOK_SECRET || '').update(`${ts}.${raw}`).digest('hex');
const a = Buffer.from(expected, 'utf8');
const b = Buffer.from(sig, 'utf8');
if (!$env.CA_WEBHOOK_SECRET || a.length !== b.length || !crypto.timingSafeEqual(a, b)) {
  return reject(401, 'Invalid signature');
}

let body;
try {
  body = JSON.parse(raw);
} catch (e) {
  return reject(400, 'Body is not valid JSON');
}

const errors = [];
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
if (!uuid.test(body.analysis_id || '')) errors.push('analysis_id must be a UUID');
if (!uuid.test(body.run_id || '')) errors.push('run_id must be a UUID');

function normUrl(u) {
  if (!u) return null;
  try {
    const url = new URL(String(u));
    if (!['http:', 'https:'].includes(url.protocol)) return null;
    url.hash = '';
    return url.toString();
  } catch (e) {
    return null;
  }
}

const company = body.company || {};
if (!company.name) errors.push('company.name is required');
const companyWebsite = normUrl(company.website);
if (company.website && !companyWebsite) errors.push('company.website is not a valid http(s) URL');
if (!companyWebsite && !company.description) errors.push('company.website or company.description is required');

const competitors = Array.isArray(body.competitors) ? body.competitors : [];
if (competitors.length !== 2) errors.push('exactly two competitors are required');
const normCompetitors = competitors.slice(0, 2).map((c, i) => {
  const website = normUrl(c && c.website);
  if (!c || !c.name) errors.push(`competitors[${i}].name is required`);
  if (!website) errors.push(`competitors[${i}].website must be a valid http(s) URL`);
  return { name: c && c.name, website };
});

if (errors.length) return reject(400, errors.join('; '));

return [
  {
    json: {
      ok: true,
      status: 202,
      request: {
        analysis_id: body.analysis_id,
        run_id: body.run_id,
        attempt: body.attempt || 1,
        callback_path: body.callback_path || '/internal/n8n/callback',
        priorities: Array.isArray(body.priorities) ? body.priorities.slice(0, 6) : [],
        targets: [
          { entity: 'company', name: company.name, website: companyWebsite, description: company.description || null },
          { entity: 'competitor_1', ...normCompetitors[0] },
          { entity: 'competitor_2', ...normCompetitors[1] },
        ],
      },
    },
  },
];
