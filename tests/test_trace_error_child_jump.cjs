'use strict';
const assert = require('node:assert/strict');
const { traceParents, traceChildren, errorChildren, longestChild, traceErrors } =
  require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'demo', revision: 'abc', module: 'cart', build: '1', artifactSha256: 'jar' };
const state = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 't', build };
function item(row, parentSpanId, error, end = '4') {
  return { row, span: { traceId: 't', spanId: row, parentSpanId, error,
    startTimeUnixNano: '1', endTimeUnixNano: end } };
}
const rows = [item('root'), item('slow', 'root', false, '99'), item('deep', 'slow', true),
  item('a', 'root', true), item('unknown', 'root'), item('b', 'root', true),
  item('invalid', 'root', 'false'), item('other'), item('x', 'other', true)];
const data = { status: 'PARTIAL', analysisRunId: 'r', indexSha256: 'i', traceId: 't',
  buildIdentity: build, spans: rows.map(x => x.span) };
function direct(displayed = rows, patch = {}) {
  const parents = traceParents({ ...data, spans: displayed.map(x => x.span), ...patch }, state, displayed);
  return traceChildren(parents, displayed).get('root') || [];
}
const children = direct();
assert.deepEqual(errorChildren(children).map(x => x.row), ['a', 'b']);
assert.deepEqual(children.map(x => x.row), ['slow', 'a', 'unknown', 'b', 'invalid']);
assert.equal(longestChild(children).target, 'slow');
assert.deepEqual(traceErrors(data, state, rows), ['deep', 'a', 'b', 'x']);
assert.deepEqual(errorChildren(direct(rows.slice(0, 3), { status: 'OBSERVED' })), []);
assert.deepEqual(errorChildren(direct(rows, { spans: [...data.spans, item('a', 'root', true).span] })), [rows[5]]);
assert.deepEqual(errorChildren(direct([item('root', 'a'), ...rows.slice(1)])), []);
for (const patch of [{ traceId: 'x' }, { analysisRunId: 'x' }, { indexSha256: 'x' },
  { buildIdentity: { ...build, module: 'other' } }, { buildIdentity: { ...build, build: '2' } },
  { status: 'MISMATCH' }]) assert.deepEqual(errorChildren(direct(rows, patch)), []);
