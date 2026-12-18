'use strict';
const assert = require('node:assert/strict');
const {serviceRecurrence} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const peer = {deploymentSha256:hash('1'),buildIdentitySha256:hash('2'),assetKind:'observed'};
const failure = {occurredAt:6,operationSha256:hash('a'),sourceSha256:hash('b'),referenceSha256:hash('c')};
const owner = {selectedPeer:peer,selectedCall:{assetSha256:hash('6')},generationSha256:hash('3'),knownAt:12,
  selectedEvent:{referenceSha256:hash('4')},selectedPeerFailure:failure};
const old = {...peer,generationSha256:owner.generationSha256,assetSha256:hash('6')};
const current = {...old,linkKnownAt:12,assetKnownAt:10,validFrom:9,validUntil:15,
  assetSourceSha256:hash('7'),linkSourceSha256:hash('8'),workloadSha256:hash('9')};
const moved = {...current,assetSha256:hash('a'),deploymentSha256:hash('b')};
const context = {origin:'synthetic',status:'complete',knownAt:12,selectedEvent:owner.selectedEvent,selectedPeerFailure:failure};
const history = {...context,atFailure:old,atInvestigation:[moved,current],change:'concurrent',serviceTeam:'unknown'};
const ref = {occurredAt:9,collectedAt:12,outcome:'failure',sourceSha256:hash('a'),referenceSha256:hash('d'),
  assetSha256:moved.assetSha256,generationSha256:moved.generationSha256,workloadSha256:moved.workloadSha256};
const empty = {deploymentSha256:peer.deploymentSha256,buildIdentitySha256:peer.buildIdentitySha256,
  successes:0,failures:0,references:[]};
const row = {...empty,deploymentSha256:moved.deploymentSha256,failures:1,references:[ref]};
const view = (patch={},change={}) => serviceRecurrence(owner,history,{...context,causation:'unknown',
  deployments:[empty,{...row,...patch}],...change});
assert.match(view().choices[0].title,/재실패 1건/);
assert.ok(view().choices[0].requests[0].lines.includes('요청 출처 '+ref.sourceSha256));
assert.match(view().choices[1].title,/재실패 0건/);
assert.match(view({failures:0,references:[]},{status:'empty'}).choices[0].title,/성공 0건/);
for (const field of ['sourceSha256','referenceSha256','assetSha256','workloadSha256','generationSha256'])
  assert.throws(()=>view({references:[{...ref,[field]:'bad'}]}));
for (const patch of [{occurredAt:8},{collectedAt:13},{generationSha256:hash('0')},{outcome:'success'}])
  assert.throws(()=>view({references:[{...ref,...patch}]}));
for (const patch of [{buildIdentitySha256:hash('d')},{failures:2,references:[ref,ref]},{deploymentSha256:peer.deploymentSha256}])
  assert.throws(()=>view(patch));
for (const patch of [{selectedEvent:{}},{selectedPeerFailure:{...failure,operationSha256:hash('0')}},
  {status:'restricted'},{status:'empty'},{knownAt:10},{deployments:[row]}]) assert.throws(()=>view({},patch));
for (const [reason,label] of [['followup_gap','공백'],['late_followup','지연'],['conflicting_followup','상충']])
  assert.ok(view({},{status:reason==='conflicting_followup'?'conflict':'partial',reason}).notice.includes(label));
