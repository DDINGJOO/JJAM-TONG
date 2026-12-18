'use strict';
const assert = require('node:assert/strict');
const {siblingEventDetails} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const event = {sourceSha256:id(1),referenceSha256:id(2),validFrom:3,validUntil:6,knownAt:4};
const span = {startUnixNano:'4000000000',endUnixNano:'5000000000'};
const row = {side:'before',deploymentSha256:id(3),assetSha256:id(4),generationSha256:id(5)};
const base = {origin:'synthetic',status:'complete',knownAt:5,serviceSha256:id(9)};
const page = call => ({...base,deployments:[{...row,references:[{spans:[call]}]}]});
const mapping = {validFrom:4,validUntil:6,linkKnownAt:5,assetKnownAt:4,linkSourceSha256:id(7),assetSourceSha256:id(8)};
const request = {sourceSha256:id(4),referenceSha256:id(5),operationSha256:id(6),outcome:'failure',occurredAt:4,collectedAt:5};
const service = {serviceSha256:id(1),deploymentSha256:id(2),buildIdentitySha256:id(3),workloadSha256:id(4),
  mappings:[mapping],requests:[request],failureObserved:true};
const view = {origin:'synthetic',status:'complete',propagation:'unknown',knownAt:5,selectedEvent:event,
  assetSha256:id(4),generationSha256:id(5),consumers:[service]};
const {serviceSha256,buildIdentitySha256,deploymentSha256,workloadSha256} = service;
const binding = {serviceSha256,buildIdentitySha256,deploymentSha256,workloadSha256};
const first = {sourceSha256:id(4),referenceSha256:id(6),occurredAt:6,collectedAt:7,outcome:'failure'};
const retired = {...binding,assetSha256:id(4),generationSha256:id(5),assetSourceSha256:id(8),
  linkSourceSha256:id(7),linkKnownAt:5,assetKnownAt:4,validUntil:6};
const successor = {...retired,deploymentSha256:id(9),generationSha256:id(2),validFrom:6};
const result = {origin:'synthetic',status:'complete',selectedEvent:event,selectedFailure:request,serviceSha256,
  retired,successor,recovery:'unknown',causation:'unknown',knownAt:9,firstRequest:first};

const claim = {ownerSha256:id(7),sourceSha256:id(8),kind:'declared',validFrom:5,validUntil:7,collectedAt:9};
const owners = {origin:'synthetic',status:'reported',firstRequest:first,serviceSha256,successor,knownAt:9,
  assetOwners:[claim],actualOwnership:'unknown',serviceTeam:'unknown'};
const show = patch => siblingEventDetails(page(span),{...page({...span,events:[event]}),relation:'time_overlap'},
  {...view,successorPage:result,ownerPage:{...owners,...patch}}).get('before:'+id(3))[1].services[0];
const lines = show({}).ownerLines.join(' ');
assert.match(lines,/실제 소유권과 서비스 담당 팀은 미확인/);
assert.ok(lines.includes(claim.ownerSha256) && lines.includes(claim.sourceSha256));
assert.match(lines,/5 이상 7 미만 · 수집 시각 9/);
for (const patch of [{serviceSha256:id(9)},{knownAt:10},{firstRequest:{...first,sourceSha256:id(1)}},
  {serviceTeam:'reported'},{actualOwnership:'reported'}, {assetOwners:[]},
  ...['assetSha256','generationSha256','deploymentSha256','buildIdentitySha256'].map(k=>({successor:{...successor,[k]:id(0)}})),
  {assetOwners:[claim,{...claim,ownerSha256:id(9)}]}, {assetOwners:[claim,claim]},
  ...[{validUntil:6},{validFrom:7},{collectedAt:10},{sourceSha256:'bad'}].map(x=>({assetOwners:[{...claim,...x}]}))])
  assert.throws(()=>show(patch));
for (const [status,reason,notice] of [['restricted',undefined,/권한/],['partial','late_contact',/이후/],
  ['partial','contact_gap',/공백/],['partial','missing_successor_owner',/없습니다/],
  ['unknown','unverified_successor',/일치하지/],['conflict','conflicting_successor_owners',/상충/]]) {
  const view = show({status,reason});
  assert.equal(view.ownerLines,undefined);
  assert.match(view.successor.at(-1),notice);
}
