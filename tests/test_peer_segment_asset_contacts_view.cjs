'use strict';
const assert = require('node:assert/strict');
const {assetContacts} = require('../jjamtong/tools/evidence_web/static/unified.js');
const a = 'a'.repeat(64), b = 'b'.repeat(64);
const request = {occurredAt:7};
const selectedAsset = {assetSha256:b,sourceSha256:a};
const assets = {request,references:[{assetSha256:a},selectedAsset]};
const team = {origin:'synthetic',request,knownAt:10,status:'reported',deploymentTeams:[{teamSha256:a}]};
const claim = {ownerSha256:a,sourceSha256:b,kind:'observed',validFrom:7,validUntil:9,collectedAt:10};
const result = {...team,deploymentStatus:team.status,actualOwnership:'unknown',selectedAsset,
  ownerClaims:[claim],confirmWith:[],reason:null};
const view = changes => assetContacts(assets,team,{...result,...changes});
assert.match(view({}).title,/자산 2 .*일치/);
assert.ok(view({}).lines.includes('관측 · 신고 출처 지문 '+b));
const other = {...claim,ownerSha256:b,kind:'declared'};
assert.ok(view({ownerClaims:[other],confirmWith:[a]}).lines.includes('확인할 배포 팀 지문 '+a));
assert.match(view({ownerClaims:[claim,other],status:'conflict',confirmWith:[a]}).title,/상충/);
assert.match(view({ownerClaims:[],status:'unknown',reason:'missing_owner_at_cutoff',confirmWith:[a]}).title,/신고 없음/);
assert.match(assetContacts(assets,team,{origin:'synthetic',status:'partial',reason:'gap'}).title,/일부/);
for (const change of [{confirmWith:[a]},{selectedAsset:{}},{deploymentTeams:[]},{knownAt:9},
  {request:{occurredAt:8}},{status:'restricted'},{status:'conflict'},{actualOwnership:'confirmed'},
  {ownerClaims:[claim,claim]},{origin:'recorded'}]) assert.throws(()=>view(change));
for (const change of [{validUntil:7},{validFrom:8},{collectedAt:11},{sourceSha256:''},{kind:'other'}])
  assert.throws(()=>view({ownerClaims:[{...claim,...change}]}));
