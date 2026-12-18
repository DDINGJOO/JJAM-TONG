'use strict';
const assert = require('node:assert/strict');
const { tracePageGuard, appendTracePage } = require('../jjamtong/tools/evidence_web/static/app.js');

function selection() {
  return { mode:'local-read-only', linkedSource:'g', ready:true, rev:{traces:2},
    ref:{run_id:'run', index_sha256:'index'}, traceSource:'live-file',
    build:{repository:'demo', revision:'a', module:'feed', build:'pkg', artifactSha256:'hash'},
    traceId:'a', traces:[{traceId:'a'}], traceOffset:1 };
}
const page = {offset:1, source:'live-file', traces:[{traceId:'b'}]};
const state = selection();
const active = tracePageGuard(state);
state.traceId = 'another';
assert.ok(active());
for (const invalid of [{source:'startup-file-capture'}, {offset:2}, {traces:[{traceId:'a'}]},
  {traces:[...page.traces, ...page.traces]}, {traces:[], hasMore:true}]) {
  assert.equal(appendTracePage(state, {...page, ...invalid}), false);
  assert.deepEqual(state.traces, [{traceId:'a'}]);
  assert.ok(active());
}
assert.ok(appendTracePage(state, page));
assert.equal(active(), false);
assert.equal(appendTracePage(state, page), false);
assert.equal(state.traceOffset, 2);
assert.deepEqual(state.traces, [{traceId:'a'}, {traceId:'b'}]);
assert.equal(state.traceId, 'another');
for (const change of [
  s => s.rev.traces++, s => s.ready = false, s => s.mode = null,
  s => s.linkedSource = 'other', s => s.traceSource = 'synthetic-sample',
  s => s.ref.index_sha256 = 'moved', s => s.ref.run_id = 'fresh',
  ...Object.keys(state.build).map(key => s => s.build[key] = 'other')
]) {
  const current = selection();
  const retry = tracePageGuard(current);
  change(current);
  assert.equal(retry(), false);
}
