'use strict';
const assert = require('node:assert/strict');
const {targetLines} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const call = n => ({referenceSha256:id(n),calls:[{sourceSha256:id(3),referenceSha256:id(n),startedAt:n,endedAt:n+1}]});
const calls = {knownAt:6,prior:call(1),following:call(2)};
const row = n => ({referenceSha256:id(n),observation:'observed',accesses:[{
  callSourceSha256:id(3),callReferenceSha256:id(n),startedAt:n,endedAt:n+1,knownAt:5,
  sourceSha256:id(4),referenceSha256:id(n),assetSha256:id(5),generationSha256:id(6)}]});
const page = {origin:'synthetic',status:'complete',prior:row(1),following:row(2),knownAt:6,
  componentCallsSha256:id(0),relation:'shared',causation:'unknown',recovery:'unknown'};
const show = patch => targetLines({...page,...patch},calls).lines.join(' ');
assert.match(show(),/세대가 같습니다/);
const following = row(2);
following.accesses[0].generationSha256=id(8);
assert.match(show({following,relation:'replaced'}),/교체/);
following.accesses.push({...row(2).accesses[0],referenceSha256:id(9)});
assert.match(show({following,relation:'overlap'}),/일부/);
assert.throws(()=>show({following}));
assert.match(show({following:{...following,accesses:[],observation:'unobserved'},relation:'unknown'}),/접근 미관측/);
for (const patch of [{callReferenceSha256:id(1)},{startedAt:1},{knownAt:7},{referenceSha256:id(1)}]) {
  const following = row(2);
  Object.assign(following.accesses[0],patch);
  assert.throws(()=>show({following}));
}
for (const status of ['restricted','partial']) {
  const result = targetLines({origin:'synthetic',status,reason:'component_access_gap'},calls);
  assert.match(result.notice,status==='restricted'?/권한/:/공백/);
  assert.equal(result.lines,undefined);
}
