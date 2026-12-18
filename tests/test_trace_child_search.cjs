'use strict';
const assert = require('node:assert/strict');
const { traceParents, traceChildren, searchChildren, errorChildren, orderChildren } =
  require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'sample', revision: 'abc', module: 'checkout', build: 'b', artifactSha256: 'jar' };
const state = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 't', build };
function item(row, parentSpanId, end, error = false) {
  return { row, span: { traceId: 't', spanId: row, parentSpanId, method: 'x99', error,
    startTimeUnixNano: '1', endTimeUnixNano: end } };
}
const rows = [item('root'), item('ax9', 'root', '2', true), item('bx9', 'root', '7'),
  item('cx9', 'root', '4', true), item('dx9', 'ax9', '9'), item('ex9'), item('X9', 'root', '8')];
const data = { status: 'PARTIAL', traceId: 't', analysisRunId: 'r', indexSha256: 'i',
  buildIdentity: build, spans: rows.map(x => x.span) };
function direct(patch = {}) {
  return traceChildren(traceParents({ ...data, ...patch }, state, rows), rows).get('root') || [];
}
const ids = list => list.map(x => x.row);
const children = direct();
assert.deepEqual(ids(searchChildren(children, ' x9 ')), ['ax9', 'bx9', 'cx9']);
assert.deepEqual(ids(searchChildren(direct({ status: 'OBSERVED' }), 'X9')), ['X9']);
assert.deepEqual(searchChildren(children, 'x99'), []);
assert.deepEqual(searchChildren(children, '.*'), []);
const errors = errorChildren(children);
assert.deepEqual(ids(orderChildren(searchChildren(errors, 'x9'))), ['cx9', 'ax9']);
assert.deepEqual(ids(orderChildren(searchChildren(errors, 'a'))), ['ax9']);
assert.deepEqual(ids(orderChildren(searchChildren(errors, ''))), ['cx9', 'ax9']);
assert.deepEqual(ids(searchChildren(children, ' ')), ['ax9', 'bx9', 'cx9', 'X9']);
for (const patch of [{ traceId: 'u' }, { analysisRunId: 'q' }, { indexSha256: 'j' },
  { buildIdentity: { ...build, build: 'c' } }, { status: 'MISMATCH' }])
  assert.deepEqual(searchChildren(direct(patch), 'x9'), []);
