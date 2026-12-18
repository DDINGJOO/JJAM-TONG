'use strict';
const assert = require('node:assert/strict');
const { traceParents } = require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'sample', revision: 'abc', module: 'checkout', build: 'b', artifactSha256: 'jar' };
const selection = { ready: true, ref: { run_id: 'r', index_sha256: 'i' }, traceId: 'one', build };
const span = (spanId, parentSpanId) => ({ traceId: 'one', spanId, parentSpanId });
const child = span('leaf', 'mid'), parent = span('mid', 'root'), root = span('root', 'missing');
const data = { status: 'PARTIAL', analysisRunId: 'r', indexSha256: 'i', traceId: 'one',
  buildIdentity: build, spans: [child, parent, root] };
const rows = [root, parent, child].map(item => ({ span: item, row: item.spanId }));
const links = (patch = {}, selected = selection) => traceParents({ ...data, ...patch }, selected, rows);
assert.deepEqual([...links()], [[parent, 'root'], [child, 'mid']]);
assert.equal(links({ status: 'OBSERVED' }).get(child), 'mid');
assert.equal(traceParents(data, selection, rows.slice(2)).size, 0);
for (const extra of [span('mid'), span('leaf'), span('missing', 'leaf'), span('missing', 'root'),
  { ...span('mid'), traceId: 'other' }])
  assert.equal(links({ spans: [...data.spans, extra] }).has(child), false);
for (const patch of [{ status: 'MISMATCH' }, { traceId: 'two' }, { analysisRunId: 'other' },
  { indexSha256: 'other' }, { buildIdentity: { ...build, build: 'new' } }])
  assert.equal(links(patch).size, 0);
assert.equal(links({}, { ...selection, traceId: 'two' }).size, 0);
assert.equal(links({}, { ...selection, ready: false }).size, 0);
