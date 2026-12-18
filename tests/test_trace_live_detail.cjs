'use strict';
const assert = require('node:assert/strict');
const { traceUpdate } = require('../jjamtong/tools/evidence_web/static/app.js');
const build = {repository:'sample', revision:'v1', module:'map', build:'package', artifactSha256:'jar'};
const selection = {ready:true, traceId:'one', ref:{run_id:'run', index_sha256:'index'}, build};
const span = {traceId:'one', spanId:'root'};
const data = {traceId:'one', status:'PARTIAL', analysisRunId:'run', indexSha256:'index',
  buildIdentity:build, spans:[span], collectionReasons:['missing']};
const previous = traceUpdate(data, selection, '');
assert.deepEqual(JSON.parse(previous), data);
assert.equal(traceUpdate(JSON.parse(previous), selection, previous), null);
for (const change of [
  {spans:[span, {...span, spanId:'second'}]}, {spans:[{...span, error:true}]},
  {collectionReasons:['other']}, {status:'OBSERVED', collectionReasons:[]},
  {status:'MISMATCH', spans:[]}, {status:'UNRESOLVED', spans:[]}
]) {
  const updated = {...data, ...change};
  assert.deepEqual(JSON.parse(traceUpdate(updated, selection, previous)), updated);
}
for (const change of [{traceId:'two'}, {analysisRunId:'other'}, {indexSha256:'new'},
  {buildIdentity:{...build, module:'other'}}, {buildIdentity:{...build, build:'new'}},
  {spans:[]}, {spans:[span, {...span, traceId:'two'}]}]) {
  assert.throws(() => traceUpdate({...data, ...change}, selection, previous), /선택한 요청/);
}
assert.throws(() => traceUpdate(data, {...selection, traceId:'two'}, previous), /선택한 요청/);
