'use strict';
const assert = require('node:assert/strict');
const { traceParents, traceAncestors } = require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'sample', revision: 'abc', module: 'checkout', build: 'b', artifactSha256: 'jar' };
const selection = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 'one', build };
const span = (spanId, parentSpanId) => ({ traceId: 'one', spanId, parentSpanId });
const top = span('top', 'missing'), a = span('a', 'top'), b = span('b', 'a');
const leaf = span('leaf', 'b'), side = span('side', 'a'), other = span('other');
const spans = [other, leaf, side, b, top, a];
function jumps(patch = {}, visible = spans) {
  const data = { status: 'PARTIAL', analysisRunId: 'r', indexSha256: 'i', traceId: 'one',
    buildIdentity: build, spans, ...patch };
  const rows = visible.map(span => ({ span, row: span.spanId }));
  return traceAncestors(traceParents(data, selection, rows), rows);
}
assert.deepEqual(jumps(), new Map([[leaf, 'top'], [side, 'top'], [b, 'top']]));
const complete = [...spans, span('missing')];
assert.equal(jumps({ status: 'OBSERVED', spans: complete }, complete).get(leaf), 'missing');
assert.deepEqual(jumps({}, spans.filter(s => s !== top)), new Map([[leaf, 'a']]));
const gap = spans.filter(s => s !== a);
assert.equal(jumps({ spans: gap }, gap).size, 0);
assert.equal(jumps({ spans: [...spans, span('leaf')] }).has(leaf), false);
for (const patch of [{ spans: [...spans, span('a')] }, { status: 'MISMATCH' },
  { traceId: 'two' }, { spans: [...spans, { ...span('x'), traceId: 'two' }] },
  { analysisRunId: 'changed' }, { indexSha256: 'changed' },
  { buildIdentity: { ...build, build: 'new' } }, { buildIdentity: { ...build, artifactSha256: 'new' } }])
  assert.equal(jumps(patch).size, 0);
top.parentSpanId = 'leaf';
assert.equal(jumps().size, 0);
