'use strict';
const assert = require('node:assert/strict');
const { traceParents, traceChildren } = require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'sample', revision: 'abc', module: 'checkout', build: 'b', artifactSha256: 'jar' };
const selection = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 'one', build };
const span = (spanId, parentSpanId) => ({ traceId: 'one', spanId, parentSpanId });
const root = span('root', 'missing'), left = span('left', 'root'), right = span('right', 'root');
const leaf = span('leaf', 'left'), other = span('other'), cousin = span('cousin', 'other');
const spans = [right, cousin, leaf, root, left, other];
const data = { status: 'PARTIAL', analysisRunId: 'r', indexSha256: 'i', traceId: 'one',
  buildIdentity: build, spans };
const rows = [root, left, leaf, right, other, cousin].map(item => ({ span: item, row: item.spanId }));
function children(patch = {}, displayed = rows) {
  return traceChildren(traceParents({ ...data, ...patch }, selection, displayed), displayed);
}
assert.deepEqual(children().get('root'), [rows[1], rows[3]]);
assert.deepEqual(children({ status: 'OBSERVED' }).get('left'), [rows[2]]);
assert.equal(children().has('leaf'), false);
assert.equal(children({}, rows.slice(1)).has('root'), false);
assert.deepEqual(children({ spans: [...spans, span('left', 'other')] }).get('root'), [rows[3]]);
for (const extra of [span('root'), span('missing', 'leaf'), { ...span('foreign', 'root'), traceId: 'two' }])
  assert.equal(children({ spans: [...spans, extra] }).has('root'), false);
for (const patch of [{ status: 'MISMATCH' }, { traceId: 'two' }, { indexSha256: 'other' },
  { analysisRunId: 'new' }, { buildIdentity: { ...build, artifactSha256: 'changed' } }])
  assert.equal(children(patch).size, 0);
