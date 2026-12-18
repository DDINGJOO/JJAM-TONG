'use strict';
const assert = require('node:assert/strict');
const {targetTeamLines} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n=>String(n).repeat(64);
const owner = n=>({status:'reported',teamSha256:id(n),
  claims:[{validFrom:3,validUntil:7,knownAt:8,sourceSha256:id(8)}]});
const paths = {serviceSha256:id(0)}, owners = {knownAt:8}, targets = {};
const page = {origin:'synthetic',status:'complete',knownAt:8,causation:'unknown',recovery:'unknown',componentOwnersSha256:id(1)};
for (const [side,n] of [['prior',2],['following',3]]) {
  paths[side] = {referenceSha256:id(n),deploymentSha256:id(n+1),workloadSha256:id(6),buildIdentitySha256:id(7)};
  const call = {callSourceSha256:id(5),callReferenceSha256:id(n)};
  targets[side] = {observation:'observed',accesses:[{...call,referenceSha256:id(4),startedAt:3,endedAt:7}]};
  owners[side] = {owners:[owner(2)]};
  page[side] = {...paths[side],serviceSha256:id(0),requestReferenceSha256:id(n),observation:'observed',
    teams:[{...call,assetOwner:owner(2),deploymentOwner:owner(n),relation:n===2?'same_team':'different_teams'}]};
}
const view = value=>targetTeamLines(value,owners,targets,paths);
const text = view(page).lines.join(' ');
for (const label of ['같은 팀','서로 다른 팀','배포 담당 팀 '+id(3),'자산 담당 팀 '+id(2),'인지 8초','실측은 조회 범위'])
  assert.ok(text.includes(label));
const row = page.following.teams[0];
const change = patch=>({...page,following:{...page.following,teams:[{...row,...patch}]}});
assert.match(view(change({deploymentOwner:{status:'unregistered'},relation:'unknown'})).lines.join(' '),/배포 담당 미등록/);
for (const patch of [{relation:'same_team'},{callReferenceSha256:id(2)},{assetOwner:owner(3)},
  {deploymentOwner:{...owner(3),claims:[{...owner(3).claims[0],knownAt:9}]}}])
  assert.throws(()=>view(change(patch)));
for (const key of ['requestReferenceSha256','deploymentSha256','serviceSha256','workloadSha256','buildIdentitySha256'])
  assert.throws(()=>view({...page,prior:{...page.prior,[key]:id(9)}}));
for (const [status,reason,notice] of [['restricted',undefined,/권한/],['partial','deployment_owner_gap',/공백/],
  ['partial','late_deployment_owner',/이후/],['conflict','conflicting_deployment_owners',/상충/],
  ['unknown','unverified_component_owners',/다릅니다/]]) {
  const result = view({origin:'synthetic',status,reason});
  assert.match(result.notice,notice);
  assert.equal(result.lines,undefined);
}
