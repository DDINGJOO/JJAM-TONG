'use strict';
const assert = require('node:assert/strict');
const { traceParents, traceChildren, orderChildren, errorChildren, longestChild, traceErrors } =
  require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'demo', revision: 'abc', module: 'cart', build: '1', artifactSha256: 'jar' };
const state = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 't', build };
function item(row, parentSpanId, nanos, error = false) {
  const start = 1700000000000000000n;
  return { row, span: { traceId: 't', spanId: row, parentSpanId, error,
    startTimeUnixNano: String(start), endTimeUnixNano: nanos == null ? null : String(start + nanos) } };
}
const rows = [item('root'), item('missing', 'root', null, true), item('short', 'root', 2n, true),
  item('deep', 'short', 500n, true), item('first', 'root', 3n), item('reverse', 'root', -1n),
  item('zero', 'root', 0n), item('second', 'root', 3n, true), item('other'), item('remote', 'other', 99n)];
const data = { status: 'PARTIAL', traceId: 't', analysisRunId: 'r', indexSha256: 'i',
  buildIdentity: build, spans: rows.map(x => x.span) };
function direct(patch = {}) {
  return traceChildren(traceParents({ ...data, ...patch }, state, rows), rows).get('root') || [];
}
const children = direct();
const ids = list => list.map(x => x.row);
const sorted = ['first', 'second', 'short', 'zero', 'missing', 'reverse'];
assert.deepEqual(ids(orderChildren(children)), sorted);
assert.deepEqual(ids(orderChildren(direct({ status: 'OBSERVED' }))), sorted);
assert.deepEqual(ids(orderChildren(errorChildren(children))), ['second', 'short', 'missing']);
assert.deepEqual(ids(errorChildren(children)), ['missing', 'short', 'second']);
assert.deepEqual(ids(children), ['missing', 'short', 'first', 'reverse', 'zero', 'second']);
assert.deepEqual(longestChild(children), { target: 'first', ties: 2, excluded: 2 });
assert.deepEqual(traceErrors(data, state, rows), ['missing', 'short', 'deep', 'second']);
for (const patch of [{ traceId: 'x' }, { analysisRunId: 'x' }, { indexSha256: 'x' },
  { buildIdentity: { ...build, module: 'tax' } }, { buildIdentity: { ...build, build: '2' } },
  { status: 'MISMATCH' }]) assert.deepEqual(orderChildren(direct(patch)), []);
