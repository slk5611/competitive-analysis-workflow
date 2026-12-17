// Minimal harness that runs an n8n Code-node source file outside n8n.
// It stubs the n8n globals ($input, $(), $env, $execution, $prevNode, this.helpers)
// so the node's logic can be unit-tested. Used by tests/test_n8n_nodes.py.
//
//   node tests/n8n/harness.mjs <fixture.json>
// fixture = { file, prelude?, env, input:[json...], nodes:{name:[json...]}, prevNode? }
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const fx = JSON.parse(readFileSync(process.argv[2], 'utf8'));

let code = readFileSync(path.join(root, 'n8n/src', fx.file), 'utf8');
if (fx.prelude) code = readFileSync(path.join(root, 'n8n/src/_callback_prelude.js'), 'utf8') + '\n' + code;

const wrap = (arr) => (arr || []).map((json) => ({ json }));
const $input = { first: () => wrap(fx.input)[0], all: () => wrap(fx.input) };
const $ = (name) => {
  const items = wrap((fx.nodes || {})[name]);
  if (!items.length) throw new Error(`harness: no fixture data for node '${name}'`);
  return { first: () => items[0], all: () => items };
};
const sent = [];
const helpers = {
  httpRequest: async (opts) => { sent.push(opts); return { statusCode: 200, body: '{}' }; },
  getBinaryDataBuffer: async () => Buffer.from(fx.rawBody || ''),
};
const fn = new Function('$input', '$', '$env', '$execution', '$prevNode', 'require', `return (async function(){\n${code}\n}).call(this);`);
try {
  const out = await fn.call({ helpers }, $input, $, fx.env || {}, { id: 'test-exec-1' }, { name: fx.prevNode || 'unknown' }, require);
  console.log(JSON.stringify({ ok: true, output: out.map((i) => i.json), sent: sent.map((s) => ({ url: s.url, headers: s.headers, body: s.body })) }));
} catch (e) {
  console.log(JSON.stringify({ ok: false, error: e.message, sent }));
}
