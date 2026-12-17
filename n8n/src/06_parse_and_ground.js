// Parse the LLM answer and check it against the sources:
// unknown citations are dropped, and facts or numbers not found in the cited text are marked unverified.
const req = $('Build LLM request').first().json;
const ev = $('Research public websites').first().json;
const ctx = $('Verify signature & validate').first().json.request;
const resp = $input.first().json;

function fail(code, message) {
  throw new Error(`${code}: ${message}`);
}

// 1. extract text per provider
let text = '';
let usage = null;
if (req.provider === 'gemini') {
  const cand = (resp.candidates || [])[0];
  if (!cand) fail('LLM_EMPTY_RESPONSE', `Gemini returned no candidates${resp.promptFeedback ? ' (' + JSON.stringify(resp.promptFeedback).slice(0, 200) + ')' : ''}`);
  if (cand.finishReason && !['STOP', 'MAX_TOKENS'].includes(cand.finishReason)) fail('LLM_BLOCKED', `Gemini finishReason=${cand.finishReason}`);
  if (cand.finishReason === 'MAX_TOKENS') fail('LLM_OUTPUT_TRUNCATED', 'Gemini hit the output token limit');
  text = ((cand.content && cand.content.parts) || []).filter((p) => !p.thought).map((p) => p.text || '').join('');
  usage = resp.usageMetadata || null;
} else if (req.provider === 'anthropic') {
  if (resp.stop_reason === 'refusal') fail('LLM_REFUSED', `Claude declined the request (${(resp.stop_details && resp.stop_details.category) || 'unspecified'})`);
  if (resp.stop_reason === 'max_tokens') fail('LLM_OUTPUT_TRUNCATED', 'Claude hit max_tokens');
  text = (resp.content || []).filter((b) => b.type === 'text').map((b) => b.text).join('');
  usage = resp.usage || null;
} else {
  const choice = (resp.choices || [])[0];
  if (!choice) fail('LLM_EMPTY_RESPONSE', 'No choices returned');
  if (choice.finish_reason === 'length') fail('LLM_OUTPUT_TRUNCATED', 'Model hit the output token limit');
  text = (choice.message && choice.message.content) || '';
  usage = resp.usage || null;
}
if (!text.trim()) fail('LLM_EMPTY_RESPONSE', 'Model returned empty text');

// Drops closing brackets that don't match and closes any left open.
// The result still goes through every check below.
function repairBrackets(s) {
  const pairs = { '}': '{', ']': '[' };
  const stack = [];
  let out = '';
  let inStr = false;
  let esc = false;
  for (const ch of s) {
    if (inStr) {
      out += ch;
      if (esc) esc = false;
      else if (ch === '\\') esc = true;
      else if (ch === '"') inStr = false;
      continue;
    }
    if (ch === '"') inStr = true;
    else if (ch === '{' || ch === '[') stack.push(ch);
    else if (ch === '}' || ch === ']') {
      if (stack[stack.length - 1] !== pairs[ch]) continue;
      stack.pop();
      out = out.replace(/,\s*$/, '');
    }
    out += ch;
  }
  out = out.replace(/,\s*$/, '');
  while (stack.length) out += stack.pop() === '{' ? '}' : ']';
  return out;
}

// 2. parse JSON (tolerate code fences / leading prose)
let report;
const cleaned = text.trim().replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/, '');
const s = cleaned.indexOf('{');
const end = cleaned.lastIndexOf('}');
const body = s >= 0 && end > s ? cleaned.slice(s, end + 1) : cleaned;
try {
  report = JSON.parse(body);
} catch (e) {
  try {
    report = JSON.parse(repairBrackets(body));
  } catch (e2) {
    fail('LLM_OUTPUT_INVALID', `Model output is not valid JSON (${e.message})`);
  }
}
for (const key of ['executive_summary', 'company_profile', 'competitor_profiles', 'comparison_table', 'recommendations']) {
  if (!report || report[key] === undefined) fail('LLM_OUTPUT_INVALID', `Model output is missing '${key}'`);
}
if (!Array.isArray(report.competitor_profiles) || report.competitor_profiles.length !== 2) {
  fail('LLM_OUTPUT_INVALID', 'competitor_profiles must contain exactly two profiles');
}

// 3. grounding
const sourceText = {};
for (const r of ev.research) for (const p of r.pages) sourceText[p.id] = `${p.title || ''}\n${p.description || ''}\n${p.text}`.toLowerCase().replace(/[ \s]+/g, ' ');
const known = new Set(Object.keys(sourceText));
const stats = { dropped_citations: 0, unverified_numbers: 0, uncited_facts: 0 };

const clean = (ids) => {
  const arr = Array.isArray(ids) ? ids.map(String) : [];
  const kept = [...new Set(arr)].filter((i) => known.has(i));
  stats.dropped_citations += new Set(arr).size - kept.length;
  return kept;
};

// e.g. 49, 1,200, 4.5, $29, €10/mo, 99.9%, 10k
const NUM_RE = /(\d[\d,]*(?:\.\d+)?)\s*(%|k\b|m\b|bn\b)?/gi;
function numbersSupported(value, ids) {
  const nums = [...String(value).matchAll(NUM_RE)].map((m) => m[1].replace(/,/g, '')).filter((x) => x.length > 0);
  if (!nums.length) return true;
  const hay = ids.map((i) => sourceText[i] || '').join(' ').replace(/,/g, '');
  return nums.every((n) => hay.includes(n) || hay.includes(String(Number(n))));
}

const UNAVAILABLE = 'Not publicly available / not verified';
function groundCell(cell) {
  if (!cell || typeof cell !== 'object') return { value: UNAVAILABLE, status: 'unavailable', source_ids: [] };
  const out = { value: String(cell.value || '').trim(), status: cell.status || 'verified', source_ids: clean(cell.source_ids) };
  if (out.status === 'unavailable' || !out.value || /not (publicly )?available|unknown|not found|n\/a/i.test(out.value) && !out.source_ids.length) {
    return { value: out.value && out.status === 'unavailable' ? out.value : UNAVAILABLE, status: 'unavailable', source_ids: [] };
  }
  if (!out.source_ids.length) { out.status = 'unverified'; stats.uncited_facts++; }
  else if (!numbersSupported(out.value, out.source_ids)) { out.status = 'unverified'; stats.unverified_numbers++; }
  else out.status = 'verified';
  return out;
}
function groundClaims(list) {
  return (Array.isArray(list) ? list : []).filter((c) => c && c.text).map((c) => {
    const ids = clean(c.source_ids);
    let verification = 'verified';
    if (!ids.length) { verification = 'unverified'; stats.uncited_facts++; }
    else if (!numbersSupported(c.text, ids)) { verification = 'unverified'; stats.unverified_numbers++; }
    return { text: String(c.text), source_ids: ids, verification };
  });
}
function groundInsights(list) {
  return (Array.isArray(list) ? list : []).filter((i) => i && i.text).map((i) => ({ text: String(i.text), supporting_source_ids: clean(i.supporting_source_ids) }));
}
const entityOf = { company: ctx.targets[0], competitor_1: ctx.targets[1], competitor_2: ctx.targets[2] };
function groundProfile(p, entity) {
  const t = entityOf[entity];
  return { entity, name: t.name, website: t.website, overview: String((p && p.overview) || ''), key_facts: groundClaims(p && p.key_facts) };
}

const out = {
  executive_summary: String(report.executive_summary || ''),
  company_profile: groundProfile(report.company_profile, 'company'),
  competitor_profiles: [groundProfile(report.competitor_profiles[0], 'competitor_1'), groundProfile(report.competitor_profiles[1], 'competitor_2')],
  comparison_table: (report.comparison_table || []).map((row) => ({
    dimension: String(row.dimension || ''),
    company: groundCell(row.company),
    competitor_1: groundCell(row.competitor_1),
    competitor_2: groundCell(row.competitor_2),
    takeaway: row.takeaway ? String(row.takeaway) : null,
  })),
  similarities: groundInsights(report.similarities),
  key_differentiators: groundInsights(report.key_differentiators),
  strengths_weaknesses: (report.strengths_weaknesses || []).filter((s) => entityOf[s.entity]).map((s) => ({
    entity: s.entity, strengths: groundInsights(s.strengths), weaknesses: groundInsights(s.weaknesses),
  })),
  market_gaps: groundInsights(report.market_gaps),
  opportunities: groundInsights(report.opportunities),
  threats: groundInsights(report.threats),
  recommendations: (report.recommendations || []).map((r, i) => ({
    priority: Number.isInteger(r.priority) && r.priority > 0 ? r.priority : i + 1,
    title: String(r.title || `Recommendation ${i + 1}`),
    rationale: String(r.rationale || ''),
    actions: (r.actions || []).map(String),
    impact: ['high', 'medium', 'low'].includes(r.impact) ? r.impact : 'medium',
    effort: ['high', 'medium', 'low'].includes(r.effort) ? r.effort : 'medium',
    supporting_source_ids: clean(r.supporting_source_ids),
  })).sort((a, b) => a.priority - b.priority),
  sources: ev.sources, // canonical list from research, never from the model
  limitations: [...new Set([...(ev.limitations || []), ...((report.limitations || []).map(String))])],
  meta: { generated_at: new Date().toISOString(), llm_provider: req.provider, llm_model: req.model, workflow_execution_id: String($execution.id) },
};
if (stats.unverified_numbers) out.limitations.push(`Grounding check: ${stats.unverified_numbers} statement(s) contained figures not found in the cited source text and are marked unverified.`);
if (stats.uncited_facts) out.limitations.push(`Grounding check: ${stats.uncited_facts} factual statement(s) had no valid citation and are marked unverified.`);
if (stats.dropped_citations) out.limitations.push(`Grounding check: ${stats.dropped_citations} citation(s) to non-existent sources were removed.`);
if (!out.comparison_table.length) fail('LLM_OUTPUT_INVALID', 'comparison_table is empty');
if (!out.recommendations.length) fail('LLM_OUTPUT_INVALID', 'no recommendations returned');

return [{ json: { report: out, llm: { provider: req.provider, model: req.model, usage }, grounding: stats } }];
