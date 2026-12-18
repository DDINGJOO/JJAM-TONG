'use strict';
const assert = require('node:assert/strict');
const { traceParents, traceChildren, longestChild } = require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'shop', revision: 'abc', module: 'cart', build: 'a', artifactSha256: 'jar' };
const state = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 't', build };
const start = 1800000000000000000n;
function item(row, parentSpanId, ns) {
  return { row, span: { traceId: 't', spanId: row, parentSpanId, startTimeUnixNano: String(start),
    endTimeUnixNano: ns == null ? undefined : String(start + ns) } };
}
const rows = [item('root'), item('a', 'root', 1000000n), item('grand', 'a', 9000000n),
  item('z', 'root', 1000001n), item('b', 'root', 1000001n), item('missing', 'root'),
  item('reverse', 'root', -1n), item('other', 'else', 8000000n)];
function result(displayed, patch = {}) {
  const data = { status: 'PARTIAL', analysisRunId: 'r', indexSha256: 'i', traceId: 't',
    buildIdentity: build, spans: displayed.map(x => x.span), ...patch };
  const groups = traceChildren(traceParents(data, state, displayed), displayed);
  return longestChild(groups.get('root') || []);
}
assert.deepEqual(result(rows), { target: 'z', ties: 2, excluded: 2 });
assert.deepEqual(result(rows.slice(0, 4), { status: 'OBSERVED' }), { target: 'z', ties: 1, excluded: 0 });
assert.equal(result([rows[0], rows[1], rows[5], rows[6]]).target, null);
assert.equal(result([...rows, item('root')]).target, null);
assert.equal(result([item('root', 'a'), ...rows.slice(1)]).target, null);
for (const patch of [{ traceId: 'x' }, { analysisRunId: 'x' }, { indexSha256: 'x' },
  { buildIdentity: { ...build, build: 'b' } }, { status: 'MISMATCH' }])
  assert.equal(result(rows, patch).target, null);
for (const invalid of ['', ' ', false, '1.5', 1800000000000000000]) {
  const bad = item('bad', 'root', 12n);
  bad.span.startTimeUnixNano = invalid;
  assert.equal(result([rows[0], rows[1], bad]).target, null);
}
