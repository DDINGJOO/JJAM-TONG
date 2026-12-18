'use strict';
const assert = require('node:assert/strict');
const {cutAssetComparison} = require('../jjamtong/tools/evidence_web/static/unified.js');
const part = x => ({namespaceSha256:'e'.repeat(64),nameSha256:x.repeat(64),versionSha256:x.repeat(64)});
const [a,b,c] = ['a','b','c'].map(part);
const edge = {parent:a,child:b};
const path = (...nodes) => ({nodes,kind:nodes.length===1?'direct':'transitive'});
const call = {assetSha256:'1'.repeat(64),assetSourceSha256:'2'.repeat(64)};
const paths = {before:{call,paths:[path(a,b)]},after:{call,paths:[path(a,b),path(b),path(c)]}};
const base = {reachedVersionSha256:b.versionSha256};
const missing = {reachedVersionSha256:c.versionSha256,status:'not_observed'};
const direct = {reachedVersionSha256:c.versionSha256,status:'direct',pathCount:1,commonEdges:[]};
const common = {runtimeImpact:'unknown',
  before:{call,versions:[{...base,status:'common',pathCount:1,commonEdges:[edge]},missing]},
  after:{call,versions:[{...base,status:'direct',pathCount:2,commonEdges:[]},direct]}};
const cut = {runtimeImpact:'unknown',selectedCut:edge,selectedSide:'before',selectedVersionSha256:b.versionSha256,
  before:{call,versions:[{...base,pathCount:1,through:1,bypass:0,declarationStatus:'common',status:'required'},missing]},
  after:{call,versions:[{...base,pathCount:2,through:1,bypass:1,declarationStatus:'direct',status:'partial_bypass'},
    {reachedVersionSha256:c.versionSha256,pathCount:1,through:0,bypass:1,declarationStatus:'direct',status:'not_traversed'}]}};
assert.deepEqual(cutAssetComparison(paths,common,cut),cut);
for (const change of [
  r=>r.selectedSide='after',r=>r.selectedCut={parent:b,child:a},r=>r.after.versions[0].through++,
  r=>r.before.call.assetSourceSha256='3'.repeat(64),r=>r.before.versions[1].through=0,
  r=>r.after.versions[0].status='required',r=>r.selectedVersionSha256=c.versionSha256
]) {
  const copy = JSON.parse(JSON.stringify(cut));
  change(copy);
  assert.throws(()=>cutAssetComparison(paths,common,copy));
}
