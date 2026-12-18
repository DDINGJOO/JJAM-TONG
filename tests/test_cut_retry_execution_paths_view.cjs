'use strict';
const assert = require('node:assert/strict');
const {executionLines} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const endpoint = (time,n) => ({generationSha256:id(n),referenceSha256:id(n),sourceSha256:id(7),
  occurredAt:time,outcome:'failure'});
const lineage = {relation:'retry',status:'complete',knownAt:22,prior:endpoint(17,1),following:endpoint(20,2)};
const page = {serviceSha256:id(6)};
const path = (row,n) => ({...row,buildIdentitySha256:id(n),deploymentSha256:id(n),workloadSha256:id(5),
  assetSha256:id(4),linkSourceSha256:id(8),assetSourceSha256:id(9),linkKnownAt:22,assetKnownAt:21,
  collectedAt:21,validFrom:row.occurredAt,validUntil:row.occurredAt+2});
const prior = path(lineage.prior,1), following = path(lineage.following,2);
const paths = {...page,prior,following,status:'complete',knownAt:22,origin:'synthetic',buildChanged:true,
  deploymentChanged:true,assetChanged:true,causation:'unknown',recovery:'unknown'};
const show = (patch,source=lineage) => executionLines({...paths,...patch},source,page,[prior,following]);
const text = show().join(' ');
for (const n of [1,2,4,5,8,9]) assert.ok(text.includes(id(n)));
assert.match(text,/빌드 변경.*자산 세대 변경.*미확인.*17초 이상 19초 미만.*20초 이상 22초 미만/);
assert.match(show({buildChanged:false,following:{...following,buildIdentitySha256:id(1)}})[0],/동일 빌드.*세대 변경/);
for (const patch of [{validFrom:21},{validUntil:20},{assetKnownAt:23},{linkKnownAt:24},{collectedAt:20},
  {generationSha256:id(3)},{assetSourceSha256:'x'},{referenceSha256:id(1)}])
  assert.throws(()=>show({following:{...following,...patch}}));
for (const patch of [{serviceSha256:id(3)},{assetChanged:false},{buildChanged:false},{recovery:'known'},
  {status:'restricted'},{deploymentChanged:false},{knownAt:21}]) assert.throws(()=>show(patch));
assert.throws(()=>show({},{...lineage,relation:'independent'}));
for (const [status,reason,re] of [['restricted',undefined,/권한/],['unknown','independent_request',/독립/],
  ['partial','execution_mapping_gap',/일부/],['conflict','ambiguous_execution_path',/상충/]])
  assert.match(executionLines({origin:'synthetic',status,reason})[0],re);
