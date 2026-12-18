'use strict';
const assert = require('node:assert/strict');
const {changeDeployments} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const change = {changeSha256:hash('a'),sourceSha256:hash('b'),collectedAt:4};
const page = {origin:'synthetic',status:'complete',knownAt:8,selectedRequest:{occurredAt:5},
  selectedImpact:{buildIdentitySha256:hash('0')},count:2,
  references:[{...change,changeSha256:hash('1')},change]};
const row = {serviceSha256:hash('2'),deploymentSha256:hash('3'),buildIdentitySha256:hash('4'),
  workloadSha256:hash('5'),assetSha256:hash('6'),linkSourceSha256:hash('7'),linkKnownAt:7,
  manifestSourceSha256:hash('8'),manifestKnownAt:4,assetSourceSha256:hash('9'),assetKnownAt:8,assetKind:'declared'};
const other = {...row,buildIdentitySha256:hash('c'),deploymentSha256:hash('d'),assetSha256:hash('e'),assetKind:'observed'};
const read = patch => changeDeployments(page,{...page,selectedChange:change,repositorySha256:hash('f'),
  deploymentAt:5,references:[row,other],...patch});
assert.match(read().title,/변경 2 .*비교 2건/);
for (const c of '23456789acdef') assert.ok(read().lines.some(line=>line.includes(hash(c))));
for (const text of ['신고','관측','장애 전파는 미확인']) assert.ok(read().lines.some(line=>line.includes(text)));
assert.match(read({count:0,status:'empty',references:[]}).title,/0건/);
for (const [reason,label] of [['missing_manifest',/명세 누락/],['late_manifest',/시점 이후/],['deployment_gap',/배포 수집 누락/]])
  assert.match(changeDeployments(page,{origin:'synthetic',status:'partial',reason}).title,label);
for (const patch of [{status:'restricted'},{selectedChange:{...change,collectedAt:3}},{deploymentAt:4},
  {selectedRequest:{occurredAt:3}},{references:[row,row]},{references:[row,{...other,linkKnownAt:9}]},
  {references:[row,{...other,buildIdentitySha256:hash('0')}]},{references:[row,{...other,assetSourceSha256:'bad'}]}])
  assert.throws(()=>read(patch));
