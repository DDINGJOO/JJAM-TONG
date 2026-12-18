'use strict';
const assert = require('node:assert/strict');
const { traceSelection, traceUpdate } = require('../jjamtong/tools/evidence_web/static/app.js');

const build = { repository:'sample', revision:'v1', module:'map', build:'package', artifactSha256:'jar' };
function selection() {
  return { mode:'local-read-only', linkedSource:'g', ready:true, traceId:'one', rev:{trace:4},
    ref:{run_id:'run', index_sha256:'index'}, build:{...build}, traces:[] };
}
const state = selection();
const active = traceSelection(state);
assert.equal(active(), true);
const latest = { traceId:'one', analysisRunId:'run', indexSha256:'index', buildIdentity:build,
  status:'PARTIAL', spans:[{traceId:'one', spanId:'new'}] };
assert.deepEqual(JSON.parse(traceUpdate(latest, state, '')), latest);
assert.throws(() => traceUpdate({...latest, buildIdentity:{...build, module:'other'}}, state, ''));
for (const change of [
  s => { s.traceId = 'two'; }, s => { s.ready = false; }, s => { s.mode = null; },
  s => { s.mode = 'synthetic-preview'; }, s => { s.linkedSource = 'other'; },
  s => { s.ref.run_id = 'another'; }, s => { s.ref.index_sha256 = 'new'; },
  s => { s.rev.trace++; }, ...Object.keys(build).map(key => s => { s.build[key] = 'changed'; })
]) {
  const current = selection();
  const retry = traceSelection(current);
  change(current);
  assert.equal(retry(), false);
}
assert.equal(traceSelection({...state, build:null})(), false);
