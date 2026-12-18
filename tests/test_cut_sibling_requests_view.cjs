'use strict';
const assert = require('node:assert/strict');
const {siblingRequestDetails,siblingLines} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const candidate = {deploymentSha256:id(1),workloadSha256:id(2),generationSha256:id(3),assetSha256:id(4)};
const call = {occurredAt:6,buildIdentitySha256:id(5)};
const peers = {sides:{before:{observedCall:call,candidates:[candidate]}}};
const cut = {selectedPeerFailure:{operationSha256:id(6)},knownAt:7,serviceSha256:id(7)};
const ref = {sourceSha256:id(8),referenceSha256:id(9),period:'after',occurredAt:7,collectedAt:7,outcome:'failure'};
const row = {...candidate,side:'before',failureAt:6,buildIdentitySha256:id(5),startInclusive:6,endExclusive:8,references:[ref]};
const page = {origin:'synthetic',status:'complete',execution:'unknown',causation:'unknown',
  knownAt:7,serviceSha256:id(7),operationSha256:id(6),deployments:[row]};
const show = (fields={},delta={}) => siblingRequestDetails(cut,peers,{...page,deployments:[{...row,...delta}],...fields}).get('before:'+candidate.deploymentSha256).join(' ');
assert.match(show(),/직전.*범위 밖.*동시.*0건.*이후.*7.*실패.*출처/);
assert.match(show({status:'empty'},{references:[],endExclusive:7}),/이후.*범위 밖/);
for (const delta of [{side:'after'},{generationSha256:id(1)},{failureAt:5},{endExclusive:9},
  {references:[ref,ref]},{references:[{...ref,period:'at'}]},{references:[{...ref,collectedAt:8}]}])
  assert.throws(()=>show({},delta));
for (const fields of [{knownAt:6},{operationSha256:id(1)},{deployments:[]},{status:'empty'}])
  assert.throws(()=>show(fields));
for (const reason of ['sibling_request_gap','late_sibling_request','unmatched_sibling_binding',
  'conflicting_sibling_request','unverified_sibling_deployments',null])
  assert(!show({status:reason?'partial':'restricted',reason}).includes(id(9)));


// Both failures can share a deployment. Neither object nor result order identifies the request.
const peer = {...candidate,status:'inspection_candidate',request:'unknown',sharedWithObserved:false,
  linkSourceSha256:id(5),assetSourceSha256:id(6)};
const retryCall = {...call,occurredAt:7};
const versions = [{status:'required',reachedVersionSha256:id(2)}];
const both = {...cut,selectedVersionSha256:id(2),selectedCut:{},before:{call,versions},after:{call:retryCall,versions}};
const groups = {after:{observedCall:retryCall,candidates:[peer]},before:{observedCall:call,candidates:[peer]}};
const retryRef = {...ref,period:'at',sourceSha256:id(3),referenceSha256:id(4),outcome:'success'};
const retry = {...row,side:'after',failureAt:7,references:[retryRef]};
for (const deployments of [[row,retry],[retry,row]]) {
  const lines = siblingLines(both,{...both,...page,sides:groups},{...page,deployments});
  const details = lines.filter(entry => typeof entry === 'object');
  assert.deepEqual(details.map(entry => entry.side),['before','after']);
  for (const [i,r] of [ref,retryRef].entries()) {
    const text = details[i].lines.join(' ');
    assert(text.includes('실패 시각 '+[6,7][i]));
    assert(text.includes('요청 '+r.referenceSha256+' · 출처 '+r.sourceSha256));
    assert(!text.includes([retryRef,ref][i].referenceSha256));
  }
}
