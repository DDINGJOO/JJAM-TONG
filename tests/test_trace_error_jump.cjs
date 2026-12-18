'use strict';
const assert = require('node:assert/strict');
const { traceErrors, errorIndex } = require('../jjamtong/tools/evidence_web/static/app.js');

const build = { repository: 'sample', revision: 'abc', module: 'checkout', build: 'b', artifactSha256: 'jar' };
const selection = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 'one', build };
const data = { status: 'PARTIAL', analysisRunId: 'r', indexSha256: 'i', traceId: 'one', buildIdentity: build };
const item = (row, error, traceId = 'one') => ({ row, span: { traceId, error } });
const rows = [item('parent', false), item('z', true), item('gap', false), item('a', true)];
assert.deepEqual(traceErrors(data, selection, rows), ['z', 'a']);
assert.deepEqual(traceErrors({ ...data, status: 'OBSERVED' }, selection, rows.slice(0, 1)), []);
assert.equal(traceErrors(data, selection, [...rows, item('foreign', true, 'two')]), null);
for (const patch of [{ status: 'MISMATCH' }, { traceId: 'two' }, { analysisRunId: 'other' },
  { indexSha256: 'other' }, { buildIdentity: { ...build, module: 'other' } }])
  assert.equal(traceErrors({ ...data, ...patch }, selection, rows), null);
for (const patch of [{ ready: false }, { traceId: 'two' }, { build: { ...build, build: 'new' } }])
  assert.equal(traceErrors(data, { ...selection, ...patch }, rows), null);
assert.equal(errorIndex(-1, 1, 3), 0);
assert.equal(errorIndex(-1, -1, 3), 2);
assert.equal(errorIndex(0, 1, 3), 1);
assert.equal(errorIndex(0, -1, 3), 2);
assert.equal(errorIndex(2, 1, 3), 0);
assert.equal(errorIndex(0, -1, 1), 0);
