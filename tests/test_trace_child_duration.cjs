'use strict';
const assert = require('node:assert/strict');
const { traceParents, traceChildren, searchChildren, errorChildren, orderChildren, childDuration } =
  require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'sample', revision: 'abc', module: 'checkout', build: 'b', artifactSha256: 'jar' };
const state = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 't', build };
const start = 1700000000000000000n;
function item(row, nanos, error = true, method = 'charge') {
  return { row, span: { spanId: row, traceId: 't', parentSpanId: row === 'root' ? null : 'root',
    method, error, startTimeUnixNano: String(start),
    endTimeUnixNano: nanos == null ? undefined : String(start + nanos) } };
}
const rows = [item('root', 5000000n), item('a', 2n), item('b', 3n), item('zero', 0n),
  item('missing'), item('reverse', -1n), item('other', 1250000n, false), item('skip', 1000000n, true, 'read')];
function children(patch = {}) {
  const data = { status: 'PARTIAL', traceId: 't', analysisRunId: 'r', indexSha256: 'i',
    buildIdentity: build, spans: rows.map(x => x.span), ...patch };
  return traceChildren(traceParents(data, state, rows), rows).get('root') || [];
}
const times = list => list.map(({ row, span }) => [row, childDuration(span)]);
const filtered = [['b', '0.000003 ms'], ['a', '0.000002 ms'], ['zero', '0 ms'],
  ['missing', '시간 확인 불가'], ['reverse', '시간 확인 불가']];
assert.deepEqual(times(orderChildren(errorChildren(searchChildren(children(), 'charge', 'method')))), filtered);
assert.deepEqual(times(children({ status: 'OBSERVED' })).slice(-2), [['other', '1.25 ms'], ['skip', '1 ms']]);
assert.equal(childDuration(item('long', 9007199254740991n).span), '9007199254.740991 ms');
for (const patch of [{ traceId: 'u' }, { analysisRunId: 'q' }, { indexSha256: 'j' },
  { buildIdentity: { ...build, build: 'c' } }, { status: 'MISMATCH' }])
  assert.deepEqual(times(children(patch)), []);
