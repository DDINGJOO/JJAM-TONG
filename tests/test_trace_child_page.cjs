'use strict';
const assert = require('node:assert/strict');
const { traceParents, traceChildren, searchChildren, errorChildren, orderChildren, childPage } =
  require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'sample', revision: 'abc', module: 'checkout', build: 'b', artifactSha256: 'jar' };
const state = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 't', build };
const rows = Array.from({ length: 14 }, (_, row) => ({ row: 'r' + row, span: {
  traceId: 't', spanId: 'c' + row, parentSpanId: row === 13 ? 'c1' : row ? 'c0' : null,
  startTimeUnixNano: '1', endTimeUnixNano: String(row + 2), error: row !== 2
} }));
function direct(patch = {}) {
  const data = { status: 'PARTIAL', traceId: 't', analysisRunId: 'r', indexSha256: 'i',
    buildIdentity: build, spans: rows.map(x => x.span), ...patch };
  return traceChildren(traceParents(data, state, rows), rows).get('r0') || [];
}
const children = direct();
assert.deepEqual(childPage(children), { items: rows.slice(1, 11), pages: 2 });
assert.deepEqual(childPage(children, 1), { items: rows.slice(11, 13), pages: 2 });
assert.equal(childPage(children.slice(0, 10)).pages, 1);
const sorted = orderChildren(searchChildren(errorChildren(direct({ status: 'OBSERVED' })), 'c'));
assert.deepEqual(childPage(sorted, 1).items, [rows[1]]);
assert.deepEqual(childPage(searchChildren(sorted, 'c1')).items, [rows[12], rows[11], rows[10], rows[1]]);
for (const patch of [{ traceId: 'u' }, { analysisRunId: 's' }, { indexSha256: 'j' },
  { buildIdentity: { ...build, build: 'z' } }, { status: 'MISMATCH' }])
  assert.deepEqual(childPage(direct(patch)), { items: [], pages: 0 });
