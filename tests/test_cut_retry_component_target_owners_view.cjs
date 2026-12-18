'use strict';
const assert = require('node:assert/strict');
const {ownerLines} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n=>String(n).repeat(64);
const target = n=>({observation:'observed',accesses:[{assetSha256:id(1),generationSha256:id(2),
  sourceSha256:id(3),referenceSha256:id(n),startedAt:n,endedAt:n+1}]});
const targets = {prior:target(4),following:target(5),knownAt:7,relation:'shared'};
const owner = n=>({observation:'observed',owners:[{accessSourceSha256:id(3),accessReferenceSha256:id(n),
  status:'reported',teamSha256:id(n),claims:[{validFrom:n,validUntil:n+1,knownAt:6,sourceSha256:id(8)}]}]});
const page = {origin:'synthetic',status:'complete',relation:'team_changed',knownAt:7,componentTargetsSha256:id(0),
  serviceTeam:'unknown',causation:'unknown',recovery:'unknown',prior:owner(4),following:owner(5)};
const show = (patch,base=targets)=>ownerLines({...page,...patch},base).lines.join(' ');
// Both claims cover their access intervals exactly, including the end boundary.
assert.match(show(),/담당 팀이 바뀌/);
const following = owner(5);
following.owners[0].teamSha256=id(4);
assert.match(show({following,relation:'same_team'}),/담당 팀이 같/);
assert.throws(()=>show({following}));
const replacement = target(5);
replacement.accesses[0].generationSha256=id(9);
assert.match(show({relation:'target_replaced'},{...targets,relation:'replaced',following:replacement}),/교체/);
following.owners[0]={accessSourceSha256:id(3),accessReferenceSha256:id(5),status:'unregistered'};
assert.match(show({following,relation:'unknown'}),/미등록/);
for (const patch of [{knownAt:8},{validFrom:5,validUntil:6},{validFrom:3,validUntil:4},{sourceSha256:''}]) {
  const prior=owner(4);
  Object.assign(prior.owners[0].claims[0],patch);
  assert.throws(()=>show({prior}));
}
page.prior.owners[0].accessReferenceSha256=id(5);
assert.throws(()=>show());
for (const [status,reason] of [['partial','target_owner_gap'],['restricted'],['conflict','conflicting_target_owners']]) {
  const result=ownerLines({origin:'synthetic',status,reason},targets);
  assert.ok(result.notice && !result.lines);
}
