'use strict';
const assert = require('node:assert/strict');
const {selectedTraceIndex, traceSelection, traceUpdate} = require('../jjamtong/tools/evidence_web/static/app.js');
const state = {mode:'local-read-only', ready:true, linkedSource:'g', rev:{trace:1},
  ref:{run_id:'a', index_sha256:'i'}, traceId:'one',
  traces:[{}, {traceId:'ONE'}, {traceId:'one'}, {traceId:'two'}],
  build:{repository:'demo', revision:'v1', build:'pkg', module:'lib', artifactSha256:'hash'}};
const detail = {status:'PARTIAL', traceId:'one', analysisRunId:'a', indexSha256:'i',
  buildIdentity:{...state.build}, spans:[{traceId:'one'}]};
assert.ok(traceUpdate(detail, state, ''));
const guard = traceSelection(state);
const index = (term = 'two') => selectedTraceIndex(state, term, guard);
assert.equal(index(), 1);
assert.equal(index('none'), 1);
assert.equal(index('On'), -1);
assert.equal(index('  '), -1);
assert.equal(selectedTraceIndex(state, 'two', null), -1);
for (const [obj, key, value] of [
  [state, 'traces', [{traceId:'ONE'}]], [state, 'traces', [...state.traces, {traceId:'one'}]],
  [state, 'ready', false], [state, 'mode', null], [state, 'linkedSource', 'other'],
  [state.ref, 'run_id', 'b'], [state.ref, 'index_sha256', 'j'], [state.rev, 'trace', 2],
  [state.build, 'module', 'other'], [state.build, 'artifactSha256', 'other'], [state, 'traceId', 'two']
]) {
  const before = obj[key];
  obj[key] = value;
  assert.equal(index('none'), -1, key);
  obj[key] = before;
}
assert.throws(() => traceUpdate({...detail, buildIdentity:{...state.build, build:'other'}}, state, ''));
