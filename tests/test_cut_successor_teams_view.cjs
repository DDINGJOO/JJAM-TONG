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
const show = (patch,ownerPage=owners) => siblingEventDetails(page(span),{...page({...span,events:[event]}),relation:'time_overlap'},
  {...view,successorPage:result,ownerPage,teamPage:{...report,...patch}}).get('before:'+id(3))[1].services[0];
const lines = show({}).ownerLines.join(' ');
assert.match(lines,/다릅니다.*실제 소유권은 미확인/);
for (const value of [team.teamSha256,team.sourceSha256,claim.ownerSha256,claim.sourceSha256,'6 이상 8 미만','5 이상 7 미만'])
  assert.ok(lines.includes(value));
assert.match(show({serviceTeams:[{...team,teamSha256:claim.ownerSha256}],identifierComparison:'same'}).ownerLines[0],/같습니다/);
for (const patch of [{knownAt:10},{firstRequest:{...first,occurredAt:7}},
  {successor:{...successor,generationSha256:id(4)}},{identifierComparison:'same'},{assetOwners:[]},
  {serviceTeams:[]},{serviceTeams:[team,team]},...[{validUntil:6},{collectedAt:10},{sourceSha256:'bad'}]
    .map(x=>({serviceTeams:[{...team,...x}]}))]) assert.throws(()=>show(patch));
assert.throws(()=>show({},{...owners,status:'restricted'}));
for (const [status,reason] of [['restricted'],['partial','late_contact'],['partial','contact_gap'],
  ['partial','missing_successor_team'],['unknown','unverified_successor_owners'],['conflict','conflicting_successor_teams']]) {
  const service = show({status,reason});
  assert.equal(service.ownerLines,undefined);
  assert.match(service.successor.at(-1),/비교할 수 없습니다/);
}
