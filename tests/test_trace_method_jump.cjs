'use strict';
const assert = require('node:assert/strict');
const { traceMethod } = require('../jjamtong/tools/evidence_web/static/app.js');

const build = { repository: 'demo', revision: 'v1', build: 'a', module: 'inventory', artifactSha256: 'a'.repeat(64) };
const ref = { run_id: 'analysis', index_sha256: 'b'.repeat(64) };
const selection = { ready: true, build, ref, traceId: '1'.repeat(32) };
const data = { status: 'PARTIAL', traceId: selection.traceId, analysisRunId: ref.run_id,
  indexSha256: ref.index_sha256, buildIdentity: { ...build } };
const symbol = { module: build.module, class: 'shop.Stock', name: 'add', descriptor: '(I)V' };
const span = { traceId: data.traceId, class: symbol.class, method: symbol.name,
  symbolStatus: 'unique-name-resolved', symbolCandidates: [symbol] };
for (const status of ['PARTIAL', 'OBSERVED'])
  assert.deepEqual(traceMethod({ ...data, status }, span, selection), ['inventory', 'shop.Stock', 'add', '(I)V']);
for (const symbolCandidates of [undefined, null, {}, [], [null], [symbol, { ...symbol, descriptor: '(J)V' }],
  ...Object.keys(symbol).map(key => [{ ...symbol, [key]: ' ' }]),
  [{ ...symbol, module: 'billing' }], [{ ...symbol, class: 'other.Stock' }], [{ ...symbol, name: 'remove' }]])
  assert.equal(traceMethod(data, { ...span, symbolCandidates }, selection), null);
for (const change of [{ status: 'MISMATCH' }, { status: 'UNRESOLVED' }, { traceId: 'other' },
  { indexSha256: 'other' }, { analysisRunId: 'new' }, { buildIdentity: null },
  ...Object.keys(build).map(key => ({ buildIdentity: { ...build, [key]: 'different' } }))])
  assert.equal(traceMethod({ ...data, ...change }, span, selection), null);
for (const change of [{ ready: false }, { ref: null }, { traceId: 'other' }, { ref: { ...ref, run_id: 'new' } }])
  assert.equal(traceMethod(data, span, { ...selection, ...change }), null);
assert.equal(traceMethod(data, { ...span, symbolStatus: 'UNRESOLVED_CODE_SYMBOL' }, selection), null);
assert.equal(traceMethod(data, { ...span, traceId: 'other' }, selection), null);
