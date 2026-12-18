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
const first = {sourceSha256:id(4),referenceSha256:id(6),occurredAt:6,collectedAt:7,outcome:'success'};
const retired = {...binding,assetSha256:id(4),generationSha256:id(5),assetSourceSha256:id(8),
  linkSourceSha256:id(7),linkKnownAt:5,assetKnownAt:4,validUntil:6};
const successor = {...retired,deploymentSha256:id(9),generationSha256:id(2),validFrom:6};
const result = {origin:'synthetic',status:'complete',selectedEvent:event,selectedFailure:request,serviceSha256,
  retired,successor,recovery:'unknown',causation:'unknown',knownAt:9,firstRequest:first};
const show = patch => siblingEventDetails(page(span),{...page({...span,events:[event]}),relation:'time_overlap'},
  {...view,successorPage:{...result,...patch}}).get('before:'+id(3))[1];
const lines = show({}).services[0].successor;
assert.match(lines[0],/교체 6초/);
assert.ok(lines[6].includes(successor.generationSha256));
assert.match(lines[8],/첫 요청 6초 · 성공/);
assert.match(lines.at(-1),/기존 배포의 복구와 인과관계는 미확인/);
assert.match(show({firstRequest:{...first,outcome:'failure'}}).services[0].successor[8],/실패/);
for (const patch of [{knownAt:6},{selectedFailure:{...request,operationSha256:id(1)}},
  {serviceSha256:id(7)},{retired:{...retired,generationSha256:id(8)}},
  {successor:{...successor,validFrom:7}},{successor:{...successor,deploymentSha256}},
  {retired:{...retired,linkSourceSha256:id(9)}},{selectedEvent:{...event,knownAt:5}},
  {firstRequest:null},{firstRequest:{...first,occurredAt:5}},{recovery:'complete'}]) assert.throws(()=>show(patch));
for (const patch of [{status:'empty',firstRequest:null},{status:'restricted'},
  ...['successor_gap','late_successor','ambiguous_successor','unverified_replacement'].map(reason=>({status:'partial',reason}))]) {
  const card = show(patch);
  assert.equal(card.services[0].successor,undefined);
  assert.ok(card.lines.some(line=>line.includes('기존 배포의 복구와 인과관계는 미확인')));
}
