'use strict';
const assert = require('node:assert/strict');
const {siblingLines} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const shared = {serviceSha256:id(1),selectedVersionSha256:id(2),knownAt:8,selectedCut:{child:id(3)}};
const call = {deploymentSha256:id(4),workloadSha256:id(5),assetSha256:id(6),generationSha256:id(7)};
const cut = {...shared,before:{versions:[]},after:{call,versions:[{status:'required',reachedVersionSha256:id(2)}]}};
const candidate = {...call,deploymentSha256:id(8),workloadSha256:id(9),linkSourceSha256:id('a'),
  assetSourceSha256:id('b'),status:'inspection_candidate',request:'unknown',sharedWithObserved:true};
const page = {origin:'synthetic',...shared,status:'complete',execution:'unknown',causation:'unknown'};
const render = (rows,fields={}) => siblingLines(cut,{...page,sides:{after:{observedCall:call,candidates:rows}},...fields}).join(' ');
assert.match(render([candidate]),/같은 자산 세대 공유.*미확인/);
assert.match(render([{...candidate,assetSha256:id('c'),sharedWithObserved:false}]),/별도 자산/);
assert.match(render([],{status:'empty'}),/후보 0건/);
for (const delta of [{request:'success'},{sharedWithObserved:false},{generationSha256:id(0)},
  {deploymentSha256:id(4)},{workloadSha256:id(5)},{assetSourceSha256:''}])
  assert.throws(()=>render([{...candidate,...delta}]));
for (const fields of [{knownAt:9},{serviceSha256:id(3)},{selectedVersionSha256:id(1)},{status:'empty'},
  {sides:{after:{observedCall:{...call,occurredAt:9},candidates:[candidate]}}}])
  assert.throws(()=>render([candidate],fields));
assert.throws(()=>render([candidate,candidate]));
for (const reason of ['sibling_mapping_gap','late_sibling_mapping','ambiguous_sibling_mapping','unverified_cut_contacts',null])
  assert(!render([candidate],{status:reason?'partial':'restricted',reason}).includes(id(8)));
cut.after.versions[0].status='partial_bypass';
assert.throws(()=>render([candidate]));
