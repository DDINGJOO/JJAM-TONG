'use strict';
const assert = require('node:assert/strict');
const { traceParents, traceChildren, untimedChildren, searchChildren, errorChildren, childPage } =
  require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'sample', revision: 'abc', module: 'checkout', build: 'b', artifactSha256: 'jar' };
const state = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 't', build };
function entry(row, end, error = true, parentSpanId = 'root', method = 'pay') {
  return { row, span: { spanId: row, traceId: 't', parentSpanId, method, error,
    startTimeUnixNano: '10', endTimeUnixNano: end } };
}
const rows = [entry('root', '20', false, null), entry('zero', '10'), entry('missing'),
  entry('other', undefined, true, 'root', 'read'), entry('nested', undefined, true, 'missing'),
  entry('reverse', '9', false), ...Array.from({length: 8}, (_, i) => entry(String(i), '11'))];
function children(patch = {}) {
  const data = { status: 'PARTIAL', traceId: 't', analysisRunId: 'r', indexSha256: 'i',
    buildIdentity: build, spans: rows.map(x => x.span), ...patch };
  return traceChildren(traceParents(data, state, rows), rows).get('root') || [];
}
const all = children();
assert.equal(childPage(all, 1).items.length, 2);
const filtered = untimedChildren(all);
assert.deepEqual(childPage(filtered).items.map(x => x.row), ['missing', 'other', 'reverse']);
assert.deepEqual(untimedChildren(errorChildren(searchChildren(all, 'pay', 'method'))).map(x => x.row), ['missing']);
assert.deepEqual(untimedChildren(searchChildren(all, 'zero')), []);
assert.equal(all.length, 12);
assert.deepEqual(untimedChildren(children({status: 'OBSERVED'})), filtered);
for (const patch of [{traceId: 'u'}, {analysisRunId: 's'}, {indexSha256: 'j'},
  {buildIdentity: {...build, build: 'c'}}, {status: 'MISMATCH'}])
  assert.deepEqual(untimedChildren(children(patch)), []);
