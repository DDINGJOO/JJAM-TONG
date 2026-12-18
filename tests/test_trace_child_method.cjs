'use strict';
const assert = require('node:assert/strict');
const { traceParents, traceChildren, searchChildren, errorChildren, orderChildren, childPage } =
  require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'sample', revision: 'abc', module: 'checkout', build: 'b', artifactSha256: 'jar' };
const state = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 't', build };
const rows = ['root', 'pay', 'pay', 'repay', undefined, 'Pay', 'pay', 'pay', ['pay']].map((method, i) => ({
  row: 'r' + i, span: { traceId: 't', spanId: i === 4 ? 'pay' : 's' + i, class: 'pay', method,
    parentSpanId: i === 6 ? 's1' : i === 0 || i === 7 ? null : 's0',
    error: i !== 3, startTimeUnixNano: '1', endTimeUnixNano: String(i + 2) }
}));
function direct(patch = {}) {
  const data = { status: 'PARTIAL', traceId: 't', analysisRunId: 'r', indexSha256: 'i',
    buildIdentity: build, spans: rows.map(x => x.span), ...patch };
  return traceChildren(traceParents(data, state, rows), rows).get('r0') || [];
}
const children = direct();
assert.deepEqual(searchChildren(children, 'pay'), [rows[4]]);
assert.deepEqual(searchChildren(children, ' pay ', 'method'), rows.slice(1, 4));
assert.deepEqual(searchChildren(children, ' ', 'method'), children);
assert.deepEqual(searchChildren(children, 's1', 'method'), []);
const errors = errorChildren(direct({ status: 'OBSERVED' }));
assert.deepEqual(childPage(orderChildren(searchChildren(errors, 'pay', 'method'))).items, [rows[2], rows[1]]);
for (const patch of [{ traceId: 'u' }, { analysisRunId: 'q' }, { indexSha256: 'j' },
  { buildIdentity: { ...build, build: 'c' } }, { status: 'MISMATCH' }])
  assert.deepEqual(searchChildren(direct(patch), 'pay', 'method'), []);
