'use strict';
const assert = require('node:assert/strict');
const {dependencyComparison} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const first = {occurredAt:1,referenceSha256:hash('1'),outcome:'failure'};
const last = {...first,occurredAt:2,referenceSha256:hash('2')};
const follow = {knownAt:3,selectedPeerFailure:first,deployments:[{references:[last]}]};
const a = {occurredAt:1,collectedAt:2,assetSha256:hash('1'),assetSourceSha256:hash('2'),
  buildIdentitySha256:hash('3'),callSha256:hash('4'),callSourceSha256:hash('5'),deploymentSha256:hash('6'),
  generationSha256:hash('7'),linkSourceSha256:hash('8'),workloadSha256:hash('9')};
const b = {...a,occurredAt:2,callSha256:hash('a'),assetSha256:hash('b')};
const row = {serviceSha256:hash('c'),before:[a],after:[b],observation:'both',changed:['asset'],bindingsChanged:true};
const view = (patch={},change={}) => dependencyComparison(follow,{origin:'synthetic',causation:'unknown',
  selectedPeerFailure:first,selectedRecurrence:last,knownAt:3,services:[{...row,...patch}],status:'complete',...change});
assert.match(view().groups[0].title,/공통 호출 · 자산 변경/);
assert.ok(view().groups[0].lines.includes('자산 출처 '+b.assetSourceSha256));
assert.deepEqual(view({},{services:[],status:'empty'}).groups,[]);
for (const side of ['before','after']) {
  const only = {serviceSha256:hash('d'),before:[],after:[],[side]:row[side],observation:side+'_only'};
  assert.match(view({},{services:[only]}).groups[0].title,/에서만 관측/);
}
for (const patch of [{knownAt:4},{selectedPeerFailure:last},{selectedRecurrence:first},{status:'restricted'},
  {services:[row,row]},{services:[]}]) assert.throws(()=>view({},patch));
for (const patch of [{changed:[]},{bindingsChanged:false},{observation:'after_only'},
  ...[{collectedAt:4},{occurredAt:1},{assetSourceSha256:'bad'},{callSha256:a.callSha256}].map(x=>({after:[{...b,...x}]}))])
  assert.throws(()=>view(patch));
for (const [reason,label] of [['dependency_gap','공백'],['late_dependency_call','지연'],['ambiguous_dependency','상충']])
  assert.ok(dependencyComparison(follow,{origin:'synthetic',status:reason==='ambiguous_dependency'?'conflict':'partial',reason}).notice.includes(label));
