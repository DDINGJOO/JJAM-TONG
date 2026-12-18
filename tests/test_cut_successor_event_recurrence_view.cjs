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
const team = {teamSha256:id(1),sourceSha256:id(2),validFrom:6,validUntil:8,collectedAt:9};
const report = {...owners,serviceTeam:'reported',serviceTeams:[team],identifierComparison:'different'};
const prior = {teamSha256:id(3),sourceSha256:id(5),validFrom:3,validUntil:6,collectedAt:8};
const comparison = {origin:'synthetic',status:'reported',serviceSha256,selectedFailure:request,firstRequest:first,
  retired,successor,knownAt:9,actualHandoff:'unknown',causation:'unknown',teamComparison:'changed',
  retiredTeams:[prior],successorTeams:[team]};
const former = {...claim,validFrom:3,validUntil:5,sourceSha256:id(6),ownerSha256:id(9)};
const change = {...comparison,retiredOwners:[former],successorOwners:[claim],
  actualOwnership:'unknown',ownerComparison:'changed'};
const selectedEvent = {...event,typeSha256:id(3),typeSourceSha256:id(4),classifiedAt:5};
const later = {...selectedEvent,referenceSha256:id(7),validFrom:6,validUntil:9,knownAt:7,classifiedAt:8};
const reportPage = {origin:'synthetic',status:'complete',selectedEvent,selectedFailure:request,firstRequest:first,
  serviceSha256,retired,successor,knownAt:9,sameEvent:'unknown',causation:'unknown',typeComparison:'same',successorEvents:[later]};
function show(patch={},ownerChangePage=change) {
  return siblingEventDetails(page(span),{...page({...span,events:[event]}),relation:'time_overlap'},
    {...view,successorPage:result,ownerPage:owners,teamPage:report,handoffPage:comparison,ownerChangePage,
      recurrencePage:{...reportPage,...patch}}).get('before:'+id(3))[1].services[0];
}
const other = {...later,typeSha256:id(1),referenceSha256:id(9)};
const lines = show({successorEvents:[other,later]}).eventLines.join(' ');
for (const value of ['같은 유형','동일 사건 여부와 장애 원인은 미확인',later.referenceSha256,selectedEvent.typeSourceSha256,
  '6초 이상 9초 미만','분류 8초',other.referenceSha256]) assert.ok(lines.includes(value));
assert.match(show({successorEvents:[other],typeComparison:'different'}).eventLines[0],/다른 유형/);
assert.match(show({status:'empty',successorEvents:[],typeComparison:'none'}).eventLines[0],/0건/);
for (const patch of [{successorEvents:[]},{successorEvents:[later,later]},{typeComparison:'different'},
  {successor:{...successor,generationSha256:id(7)}},{selectedEvent:{...selectedEvent,validFrom:2}},
  {firstRequest:{...first,referenceSha256:id(8)}},{sameEvent:'yes'},
  ...[{validUntil:6},{classifiedAt:10},{typeSourceSha256:id(8)},{referenceSha256:event.referenceSha256}]
    .map(x=>({successorEvents:[{...later,...x}]}))]) assert.throws(()=>show(patch));
for (const [status,reason] of [['restricted'],['partial','recurrence_gap'],['partial','late_event_type'],
  ['partial','event_binding_mismatch'],['unknown','missing_event_type'],['unknown','unverified_owner_change']]) {
  const serviceRow = show({status,reason});
  assert.equal(serviceRow.eventLines,undefined);
  assert.match(serviceRow.successor.at(-1),/비교를 보류/);
}
assert.equal(show({},{origin:'synthetic',status:'restricted'}).eventLines,undefined);
