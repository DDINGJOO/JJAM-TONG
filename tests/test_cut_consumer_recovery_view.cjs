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
const again = {...first,referenceSha256:id(7),occurredAt:8,collectedAt:8,outcome:'failure'};
const result = {origin:'synthetic',status:'complete',selectedEvent:event,selectedFailure:request,binding,
  assetSha256:id(4),generationSha256:id(5),assetSourceSha256:id(8),linkSourceSha256:id(7),
  recovery:'unknown',causation:'unknown',knownAt:9,observedCount:2,firstSuccess:first,subsequentFailure:again};
const show = patch => siblingEventDetails(page(span),{...page({...span,events:[event]}),relation:'time_overlap'},
  {...view,recoveryPage:{...result,...patch}}).get('before:'+id(3))[1];
const lines = show({}).services[0].recovery;
assert.match(lines[2],/첫 성공 6초/);
assert.ok(lines[3].includes(again.referenceSha256));
assert.match(lines.at(-1),/마지막 관측 8초.*전체 복구와 인과관계는 미확인/);
assert.match(show({observedCount:3}).services[0].recovery.at(-1),/시각은 미확인/);
assert.match(show({firstSuccess:null,subsequentFailure:null}).services[0].recovery[2],/성공 요청 미관측/);
for (const patch of [{knownAt:7},{selectedFailure:{...request,operationSha256:id(1)}},
  {binding:{...binding,workloadSha256:id(8)}},{generationSha256:id(8)},{assetSourceSha256:id(1)},
  {selectedEvent:{...event,knownAt:5}},{firstSuccess:null},{firstSuccess:{...first,occurredAt:5}},
  {subsequentFailure:{...again,occurredAt:6}},{firstSuccess:{...first,referenceSha256:id(5)}},
  {observedCount:1},{recovery:'complete'}]) assert.throws(()=>show(patch));
for (const patch of [{status:'empty',observedCount:0,firstSuccess:null,subsequentFailure:null},
  {status:'restricted'},...['event_not_ended','followup_gap','late_followup','changed_binding',
    'conflicting_followup','unverified_consumer_failure'].map(reason=>({status:'partial',reason}))]) {
  const card = show(patch);
  assert.equal(card.services[0].recovery,undefined);
  assert.match(card.lines.at(-1),/미확인/);
}
