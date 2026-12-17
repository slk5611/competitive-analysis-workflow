// Collect public pages for the company and both competitors.
// Follows robots.txt, skips login/checkout pages, and only fetches public hosts.
const dns = require('dns').promises;
const net = require('net');
const { URL } = require('url'); // URL is not a global in the n8n task-runner sandbox
const HTTP = this.helpers;
const ctx = $('Verify signature & validate').first().json.request;

const UA = $env.CA_RESEARCH_USER_AGENT || 'CompetitiveAnalysisPoC/1.0';
const UA_TOKEN = UA.split('/')[0].toLowerCase();
const MAX_PAGES = Math.max(1, Math.min(10, parseInt($env.CA_MAX_PAGES_PER_COMPANY || '6', 10)));
const MAX_CHARS_PER_PAGE = 8000;
const TIMEOUT_MS = 15000;

const CATEGORIES = [
  { type: 'pricing', re: /(pricing|plans|price|packages|buy)(\/|$|\?|-)/i, guess: '/pricing' },
  { type: 'product / features', re: /(features|product|platform|solutions?|capabilities|how-it-works)(\/|$|\?|-)/i, guess: '/features' },
  { type: 'customers / case studies', re: /(customers|case-stud|stories|testimonials)(\/|$|\?|-)/i, guess: null },
  { type: 'about / company', re: /(about|company|who-we-are)(\/|$|\?|-)/i, guess: '/about' },
  { type: 'blog / news / press', re: /(blog|news|press|newsroom|insights)(\/|$|\?|-)/i, guess: null },
];

const SKIP_LINK = /(^|[./-])(app|dashboard|account|my|portal)\.|\/(login|log-in|signin|sign-in|signup|sign-up|register|join|account|checkout|cart|auth|oauth|sso|password|trial|demo-request|get-started)(\/|$)/i;

function isPrivateIp(ip) {
  if (net.isIPv4(ip)) {
    const [a, b] = ip.split('.').map(Number);
    return a === 10 || a === 127 || a === 0 || (a === 169 && b === 254) || (a === 172 && b >= 16 && b <= 31) ||
      (a === 192 && b === 168) || (a === 100 && b >= 64 && b <= 127) || a >= 224;
  }
  const v = ip.toLowerCase();
  return v === '::1' || v === '::' || v.startsWith('fc') || v.startsWith('fd') || v.startsWith('fe80') || v.startsWith('::ffff:127.') || v.startsWith('::ffff:10.') || v.startsWith('::ffff:192.168.');
}

const hostCheckCache = {};
async function assertPublicHost(hostname) {
  if (hostCheckCache[hostname] !== undefined) {
    if (hostCheckCache[hostname]) throw new Error(hostCheckCache[hostname]);
    return;
  }
  let problem = '';
  const h = hostname.toLowerCase();
  if (h === 'localhost' || h.endsWith('.local') || h.endsWith('.internal') || h.endsWith('.localhost')) problem = `Blocked non-public host ${hostname}`;
  else if (net.isIP(h)) problem = isPrivateIp(h) ? `Blocked private address ${hostname}` : '';
  else {
    try {
      const addrs = await dns.lookup(h, { all: true });
      if (addrs.some((a) => isPrivateIp(a.address))) problem = `Blocked host resolving to a private address: ${hostname}`;
    } catch (e) {
      problem = `DNS lookup failed for ${hostname} (${e.code || e.message})`;
    }
  }
  hostCheckCache[hostname] = problem;
  if (problem) throw new Error(problem);
}

async function fetchText(url, accept = 'text/html,application/xhtml+xml') {
  const u = new URL(url);
  await assertPublicHost(u.hostname);
  const res = await HTTP.httpRequest({
    method: 'GET',
    url,
    headers: { 'user-agent': UA, accept, 'accept-language': 'en' },
    timeout: TIMEOUT_MS,
    returnFullResponse: true,
    ignoreHttpStatusErrors: true,
    encoding: 'text',
    json: false,
  });
  const ctype = String((res.headers && (res.headers['content-type'] || res.headers['Content-Type'])) || '');
  return { status: res.statusCode, body: typeof res.body === 'string' ? res.body : String(res.body || ''), contentType: ctype };
}

function parseRobots(txt) {
  const groups = [];
  let cur = null;
  let lastWasAgent = false;
  for (const line0 of String(txt || '').split(/\r?\n/)) {
    const line = line0.replace(/#.*$/, '').trim();
    const m = line.match(/^([A-Za-z-]+)\s*:\s*(.*)$/);
    if (!m) continue;
    const key = m[1].toLowerCase();
    const val = m[2].trim();
    if (key === 'user-agent') {
      if (!cur || !lastWasAgent) { cur = { agents: [], rules: [], delay: null }; groups.push(cur); }
      cur.agents.push(val.toLowerCase());
      lastWasAgent = true;
      continue;
    }
    lastWasAgent = false;
    if (!cur) continue;
    if (key === 'allow' || key === 'disallow') cur.rules.push({ allow: key === 'allow', path: val });
    if (key === 'crawl-delay') cur.delay = parseFloat(val) || null;
  }
  const mine = groups.filter((g) => g.agents.some((a) => a !== '*' && UA_TOKEN.includes(a)));
  const star = groups.filter((g) => g.agents.includes('*'));
  const chosen = mine.length ? mine : star;
  return {
    rules: chosen.flatMap((g) => g.rules).filter((r) => r.path !== '' || !r.allow),
    delay: chosen.map((g) => g.delay).find((d) => d) || null,
  };
}

function robotsAllows(robots, url) {
  const u = new URL(url);
  const path = u.pathname + (u.search || '');
  let best = null;
  for (const r of robots.rules) {
    if (r.path === '') continue; // "Disallow:" (empty) = allow all
    const re = new RegExp('^' + r.path.replace(/[.+?^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\\\$$/, '$'));
    if (re.test(path) && (!best || r.path.length > best.path.length || (r.path.length === best.path.length && r.allow))) best = r;
  }
  return !best || best.allow;
}

function decodeEntities(s) {
  return s
    .replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"').replace(/&#39;|&apos;/g, "'").replace(/&rsquo;|&lsquo;/g, "'").replace(/&rdquo;|&ldquo;/g, '"')
    .replace(/&mdash;/g, '—').replace(/&ndash;/g, '–').replace(/&hellip;/g, '…')
    .replace(/&#(\d+);/g, (_, d) => String.fromCharCode(Number(d)))
    .replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCharCode(parseInt(h, 16)));
}

function extract(html) {
  const title = decodeEntities(((html.match(/<title[^>]*>([\s\S]*?)<\/title>/i) || [])[1] || '').replace(/\s+/g, ' ').trim());
  const meta = (name) => {
    const re = new RegExp(`<meta[^>]+(?:name|property)=["']${name}["'][^>]*>`, 'i');
    const tag = (html.match(re) || [])[0] || '';
    return decodeEntities(((tag.match(/content=["']([^"']*)["']/i) || [])[1] || '').trim());
  };
  const description = meta('description') || meta('og:description');
  let body = html
    .replace(/<!--[\s\S]*?-->/g, ' ')
    .replace(/<(script|style|noscript|svg|iframe|template)[\s\S]*?<\/\1>/gi, ' ')
    .replace(/<(nav|footer)[\s\S]*?<\/\1>/gi, ' ')
    .replace(/<\/(p|div|li|h[1-6]|tr|section|article|br)>/gi, '\n')
    .replace(/<(br|hr)\s*\/?>/gi, '\n')
    .replace(/<h([1-6])[^>]*>/gi, '\n## ')
    .replace(/<li[^>]*>/gi, '\n- ')
    .replace(/<[^>]+>/g, ' ');
  body = decodeEntities(body).replace(/[ \t\f\v]+/g, ' ').replace(/\s*\n\s*/g, '\n').replace(/\n{2,}/g, '\n').trim();
  const lines = [...new Set(body.split('\n').map((l) => l.trim()).filter((l) => l.length > 2))];
  return { title, description, text: lines.join('\n') };
}

function discoverLinks(html, baseUrl) {
  const base = new URL(baseUrl);
  const baseHost = base.hostname.replace(/^www\./, '');
  const found = [];
  const re = /<a\s[^>]*href=["']([^"'#]+)["'][^>]*>([\s\S]*?)<\/a>/gi;
  let m;
  while ((m = re.exec(html)) && found.length < 400) {
    try {
      const u = new URL(decodeEntities(m[1]).trim(), base);
      if (!['http:', 'https:'].includes(u.protocol)) continue;
      const host = u.hostname.replace(/^www\./, '');
      if (host !== baseHost && !host.endsWith('.' + baseHost)) continue;
      if (SKIP_LINK.test(u.hostname + u.pathname)) continue; // never crawl auth/checkout areas
      u.hash = '';
      u.search = ''; // drop tracking params
      const text = m[2].replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
      found.push({ url: u.toString(), path: u.pathname.toLowerCase(), text });
    } catch (e) { /* ignore bad href */ }
  }
  return found;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function researchTarget(target) {
  const out = { entity: target.entity, name: target.name, website: target.website, pages: [], limitations: [] };
  if (!target.website) {
    out.limitations.push(`${target.name}: no website supplied; only the customer-provided description is available.`);
    return out;
  }
  const origin = new URL(target.website).origin;

  // 1. robots.txt
  let robots = { rules: [], delay: null };
  try {
    const r = await fetchText(origin + '/robots.txt', 'text/plain,*/*');
    if (r.status === 200 && !/<html/i.test(r.body.slice(0, 500))) robots = parseRobots(r.body);
    else if (r.status === 401 || r.status === 403) {
      out.limitations.push(`${target.name}: robots.txt is access-restricted (${r.status}); site treated as off-limits.`);
      return out;
    }
  } catch (e) {
    out.limitations.push(`${target.name}: could not reach ${origin} (${e.message}).`);
    return out;
  }
  const delayMs = robots.delay ? Math.min(robots.delay, 5) * 1000 : 300;

  // 2. homepage + link discovery
  const queue = [{ url: target.website, type: 'homepage' }];
  const seen = new Set();
  const visit = async (entry) => {
    const key = entry.url.replace(/\/$/, '');
    if (seen.has(key)) return null;
    seen.add(key);
    if (!robotsAllows(robots, entry.url)) {
      out.limitations.push(`${target.name}: ${entry.url} disallowed by robots.txt - not fetched.`);
      return null;
    }
    try {
      const r = await fetchText(entry.url);
      if (r.status === 401 || r.status === 403 || r.status === 429) {
        out.limitations.push(`${target.name}: ${entry.url} returned ${r.status} (access restricted / rate limited) - skipped, not bypassed.`);
        return null;
      }
      if (r.status >= 400) {
        if (!entry.guess) out.limitations.push(`${target.name}: ${entry.url} returned HTTP ${r.status}.`);
        return null;
      }
      if (r.contentType && !/html/i.test(r.contentType)) return null;
      const ex = extract(r.body);
      if (ex.text.length < 200) {
        out.limitations.push(`${target.name}: ${entry.url} has little server-rendered text (likely JavaScript-rendered); content may be incomplete.`);
      }
      if (ex.text.length < 40 && !ex.description) return { html: r.body };
      out.pages.push({
        url: entry.url,
        page_type: entry.type,
        title: ex.title || null,
        description: ex.description || null,
        text: ex.text.slice(0, MAX_CHARS_PER_PAGE),
        truncated: ex.text.length > MAX_CHARS_PER_PAGE,
        fetched_at: new Date().toISOString(),
      });
      return { html: r.body };
    } catch (e) {
      out.limitations.push(`${target.name}: failed to fetch ${entry.url} (${e.message}).`);
      return null;
    }
  };

  const home = await visit(queue[0]);
  const links = home ? discoverLinks(home.html, target.website) : [];
  const plan = [];
  for (const cat of CATEGORIES) {
    const candidates = links
      .filter((l) => cat.re.test(l.path + '/') || cat.re.test(l.text.replace(/\s+/g, '-') + '/'))
      .sort((a, b) => a.path.split('/').length - b.path.split('/').length || a.path.length - b.path.length);
    const used = new Set(plan.map((p) => p.url.replace(/\/$/, '')).concat([target.website.replace(/\/$/, '')]));
    const pick = candidates.find((c) => !used.has(c.url.replace(/\/$/, '')));
    if (pick) plan.push({ url: pick.url, type: cat.type });
    else if (cat.guess && !used.has(origin + cat.guess)) plan.push({ url: origin + cat.guess, type: cat.type, guess: true });
  }
  for (const entry of plan) {
    if (out.pages.length >= MAX_PAGES) break;
    await sleep(delayMs);
    await visit(entry);
  }
  if (!out.pages.length) out.limitations.push(`${target.name}: no public page content could be collected.`);
  const types = new Set(out.pages.map((p) => p.page_type));
  if (!types.has('pricing')) out.limitations.push(`${target.name}: no public pricing page was found or accessible.`);
  return out;
}

// run all three in parallel
const results = await Promise.all(ctx.targets.map(researchTarget));

// Number sources globally: S1..Sn
let n = 0;
const sources = [];
for (const r of results) {
  for (const p of r.pages) {
    p.id = `S${++n}`;
    sources.push({ id: p.id, entity: r.entity, url: p.url, title: p.title, page_type: p.page_type, fetched_at: p.fetched_at });
  }
}
const totalPages = sources.length;
if (totalPages === 0) {
  throw new Error('NO_PUBLIC_EVIDENCE: no public web pages could be collected for any of the three companies. ' +
    results.flatMap((r) => r.limitations).slice(0, 6).join(' '));
}

return [{
  json: {
    research: results,
    sources,
    limitations: results.flatMap((r) => r.limitations),
    stats: { pages: totalPages, per_entity: Object.fromEntries(results.map((r) => [r.entity, r.pages.length])) },
  },
}];
