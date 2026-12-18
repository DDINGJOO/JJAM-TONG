'use strict';
const assert = require('node:assert/strict');
const {commonEdgeVersions} = require('../jjamtong/tools/evidence_web/static/unified.js');
const part = n => ({namespaceSha256:'a'.repeat(64),nameSha256:n.repeat(64),versionSha256:n.repeat(64)});
const [a,b,c,d] = ['1','2','3','4'].map(part);
const path = (...nodes) => ({nodes,kind:nodes.length===1?'direct':'transitive'});
const meta = {declarations:[{sourceSha256:'e'.repeat(64),knownAt:5}]};
const page = {serviceSha256:'f'.repeat(64),before:{...meta,paths:[path(a,d),path(b,d)]},
  after:{...meta,paths:[path(b),path(a,b),path(a,c,d),path(b,c,d)]}};
const row = (n,status,pathCount,commonEdges=[]) => ({
  reachedVersionSha256:n.versionSha256,status,pathCount,commonEdges});
const result = {...page,runtimeImpact:'unknown',
  before:{...meta,versions:[{status:'not_observed',reachedVersionSha256:b.versionSha256},row(d,'no_common_edge',2)]},
  after:{...meta,versions:[row(b,'direct',2),row(d,'common',2,[{parent:c,child:d}])]}};
const rows = commonEdgeVersions(page,result);
assert.deepEqual(rows.map(r=>r.builds.map(s=>s.status)),[['not_observed','direct'],['no_common_edge','common']]);
assert.deepEqual(rows[1].builds[1].commonEdges,[{parent:c,child:d}]);
for (const change of [
  copy=>copy.after.versions[1].commonEdges.splice(0,1,{parent:d,child:c}),
  copy=>copy.after.versions[1].commonEdges[0].parent.namespaceSha256='b'.repeat(64),
  copy=>copy.after.versions[1].pathCount--,
  copy=>copy.before.versions[0].status='direct',
  copy=>copy.after.declarations[0].knownAt++,
  copy=>copy.serviceSha256='0'.repeat(64),
  copy=>copy.runtimeImpact='confirmed'
]) {
  const copy = JSON.parse(JSON.stringify(result));
  change(copy);
  assert.throws(()=>commonEdgeVersions(page,copy));
}
