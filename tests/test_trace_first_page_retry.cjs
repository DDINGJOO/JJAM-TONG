'use strict';
const assert = require('node:assert/strict');
const { tracePageGuard, replaceTracePage } = require('../jjamtong/tools/evidence_web/static/app.js');

function selected() {
  return { mode: 'local-read-only', ready: true, linkedSource: 'generation', rev: { traces: 1 },
    ref: { run_id: 'r', index_sha256: 'i' },
    build: { repository: 'repo', revision: 'v', module: 'm', build: 'b', artifactSha256: 'x' },
    traceId: 'opened', traces: [{ traceId: 'old' }], traceOffset: 1, traceSource: 'live-file' };
}
const page = { source: 'live-file', offset: 0, traces: [{ traceId: 'fresh' }], hasMore: true };
const state = selected();
const retry = tracePageGuard(state);
assert.ok(retry());
state.rev.traces++;
assert.equal(retry(), false);
for (const bad of [{ offset: 1 }, { traces: [] }, { source: null }, { traces: [...page.traces, ...page.traces] }]) {
  assert.equal(replaceTracePage(state, { ...page, ...bad }), false);
  assert.deepEqual(state.traces, [{ traceId: 'old' }]);
}
assert.ok(replaceTracePage(state, page));
assert.deepEqual(state.traces, page.traces);
assert.equal(state.traceOffset, 1);
assert.equal(state.traceId, 'opened');
assert.ok(replaceTracePage(state, { ...page, traces: [], hasMore: false }));
assert.equal(state.traceOffset, 0);
for (const change of [s => s.ready = false, s => s.mode = null, s => s.linkedSource = 'next',
  s => s.ref.index_sha256 = 'other', s => s.ref.run_id = 'new', s => s.build.artifactSha256 = 'different']) {
  const selection = selected();
  const active = tracePageGuard(selection);
  change(selection);
  assert.equal(active(), false);
}
