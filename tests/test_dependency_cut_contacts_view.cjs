'use strict';
const assert = require('node:assert/strict');
const {cutContactLines} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const shared = {serviceSha256:id(1),knownAt:8,selectedCut:{parent:id(2),child:id(3)}};
const cut = {...shared}, contacts = {};
for (const [side,n] of [['before',4],['after',5]]) {
  const call = {deploymentSha256:id(n),occurredAt:n};
  const ref = {validFrom:n,validUntil:n+1,collectedAt:7,sourceSha256:id(6)};
  cut[side] = {call,versions:[{status:'required',reachedVersionSha256:id(n)}]};
  contacts[side] = {call,requiredVersions:[id(n)],serviceTeams:[{...ref,teamSha256:id(n)}],
    assetOwners:[{...ref,ownerSha256:id(7),kind:'declared'}]};
}
const page = {...shared,origin:'synthetic',status:'complete',contacts,actualOwnership:'unknown',
  runtimeImpact:'unknown',execution:'unknown',causation:'unknown',serviceTeamChange:'changed',assetOwnerChange:'unchanged'};
assert.deepEqual(cutContactLines(cut,page).slice(0,2),['서비스 담당 팀 · 변경','자산 소유자 · 유지']);
for (const mutate of [
  p=>p.contacts.after.call.deploymentSha256=id(9),p=>p.contacts.after.requiredVersions=[],
  p=>p.contacts.before.assetOwners[0].collectedAt=9,p=>p.contacts.after.serviceTeams[0].validUntil=5,
  p=>p.contacts.after.serviceTeams.push({...p.contacts.after.serviceTeams[0],teamSha256:id(9)}),
  p=>p.selectedCut.child=id(9),p=>p.assetOwnerChange='changed',p=>p.serviceSha256=id(8)
]) {
  const copy = JSON.parse(JSON.stringify(page));
  mutate(copy);
  assert.throws(()=>cutContactLines(cut,copy));
}
for (const status of ['not_observed','partial_bypass']) {
  cut.before.versions[0].status=status;
  assert.throws(()=>cutContactLines(cut,page));
  const lines = cutContactLines(cut,{...page,contacts:{after:contacts.after},
    serviceTeamChange:'unknown',assetOwnerChange:'unknown'});
  assert.equal(lines.filter(s=>s.includes('변경 미확인')).length,2);
  assert(!lines.join('').includes(id(4)));
}
for (const reason of ['late_contact','contact_gap','conflicting_cut_contacts','unverified_cut_assets',null]) {
  const lines = cutContactLines(cut,{...page,status:reason?'partial':'restricted',reason});
  assert(!lines.join('').includes(id(6)));
}
