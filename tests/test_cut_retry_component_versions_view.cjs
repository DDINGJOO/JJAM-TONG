'use strict';
const assert = require('node:assert/strict');
const {versionLines} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const row = n => ({referenceSha256:id(n),buildIdentitySha256:id(n+1),included:true,
  versionsSha256:[id(n+2)],inventories:[{sourceSha256:id(n+3),knownAt:n}]});
const paths = {prior:row(1),following:row(5),status:'complete',knownAt:7,buildChanged:true,assetChanged:false};
const sample = {...paths,origin:'synthetic',nameSha256:id(3),namespaceSha256:id(2),executionPathsSha256:id(0),
  change:'version_changed',execution:'unknown',causation:'unknown',recovery:'unknown'};
const show = patch => versionLines({...sample,...patch},paths).join(' ');
const text = show();
for (const n of [2,3,4,6,7,8]) assert.ok(text.includes(id(n)));
assert.match(text,/버전 변경.*미확인.*인지 1초.*인지 5초/);
assert.match(show({change:'unchanged',following:{...row(5),versionsSha256:[id(3)]}}),/버전 유지/);
const absent = n => ({...row(n),included:false,versionsSha256:[]});
assert.match(show({change:'absent',prior:absent(1),following:absent(5)}),/모두 미포함/);
assert.match(show({change:'added',prior:absent(1)}),/재시도에만 포함/);
assert.match(show({change:'removed',following:absent(5)}),/선행 실패에만 포함/);
for (const patch of [{included:false},{referenceSha256:id(2)},{buildIdentitySha256:id(3)},
  {versionsSha256:[id(4),id(4)]},{inventories:[]},{inventories:[{sourceSha256:id(2),knownAt:8}]}])
  assert.throws(()=>show({following:{...row(5),...patch}}));
for (const patch of [{status:'restricted'},{change:'absent'},{execution:'confirmed'},{knownAt:8},{nameSha256:'x'}])
  assert.throws(()=>show(patch));
for (const [status,reason,expected] of [['restricted',null,/권한/],['partial','inventory_gap',/공백/],
  ['conflict','conflicting_inventory',/상충/],['unknown','unverified_execution_paths',/일치하지/]])
  assert.match(versionLines({origin:'synthetic',status,reason})[0],expected);
