'use strict';
const assert = require('node:assert/strict');
const { traceParents, traceChildren, traceSiblings } = require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'sample', revision: 'abc', module: 'checkout', build: 'b', artifactSha256: 'jar' };
const selection = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 'one', build };
const span = (spanId, parentSpanId) => ({ traceId: 'one', spanId, parentSpanId });
const root = span('root'), a = span('a', 'root'), b = span('b', 'root'), c = span('c', 'root');
const leaf = span('leaf', 'a'), other = span('other'), cousin = span('cousin', 'other');
const rows = [root, a, leaf, b, c, other, cousin].map(span => ({ span, row: span.spanId }));
const spans = [c, b, a, root, leaf, other, cousin];
function adjacent(patch = {}, displayed = rows) {
  const data = { status: 'PARTIAL', analysisRunId: 'r', indexSha256: 'i', traceId: 'one',
    buildIdentity: build, spans, ...patch };
  return traceSiblings(traceChildren(traceParents(data, selection, displayed), displayed));
}
const links = adjacent();
assert.equal(links.size, 3);
assert.deepEqual(links.get(a), { previous: undefined, next: rows[3] });
assert.deepEqual(links.get(b), { previous: rows[1], next: rows[4] });
assert.deepEqual(links.get(c), { previous: rows[3], next: undefined });
assert.equal(adjacent({ status: 'OBSERVED' }).get(b).next.span, c);
assert.equal(adjacent({}, rows.slice(1)).size, 0);
assert.equal(adjacent({ spans: spans.filter(s => s !== root) }).size, 0);
assert.equal(adjacent({ spans: [...spans, span('a', 'other')] }).has(a), false);
for (const patch of [{ spans: [...spans, span('root')] }, { status: 'MISMATCH' },
  { traceId: 'two' }, { spans: [...spans, { ...span('x'), traceId: 'two' }] },
  { analysisRunId: 'changed' }, { indexSha256: 'changed' },
  { buildIdentity: { ...build, build: 'new' } }, { buildIdentity: { ...build, artifactSha256: 'new' } }])
  assert.equal(adjacent(patch).size, 0);
root.parentSpanId = 'leaf';
assert.equal(adjacent().size, 0);
