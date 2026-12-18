'use strict';
const assert = require('node:assert/strict');
const {changeReplacement} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const before = {serviceSha256:hash('2'),deploymentSha256:hash('3'),buildIdentitySha256:hash('4'),
  workloadSha256:hash('5'),assetSha256:hash('6'),linkSourceSha256:hash('7'),linkKnownAt:7,
  manifestSourceSha256:hash('8'),manifestKnownAt:4,assetSourceSha256:hash('9'),assetKnownAt:8,assetKind:'declared'};
const after = {...before,buildIdentitySha256:hash('c'),deploymentSha256:hash('d'),assetSha256:hash('e'),
  manifestSourceSha256:hash('f'),assetKind:'observed'};
const page = {origin:'synthetic',status:'complete',knownAt:12,deploymentAt:6,selectedChange:{changeSha256:hash('1')},
  count:2,references:[after,before]};
const read = patch => changeReplacement(page,{...page,selectedDeployment:before,replacementAt:10,changeState:'retained',
  rollbackIntent:'unknown',incidentResolution:'unknown',count:1,references:[after],...patch});
assert.match(read().title,/자산 2/);
for (const c of '23456789cdef') assert.ok(read().lines.some(line => line.includes(hash(c))));
assert.match(read().lines.join(' '),/변경 유지.*장애 해소 여부는 미확인/);
assert.match(read({changeState:'excluded'}).lines[0],/변경 제외/);
for (const [status,reason,label] of [['empty','no_replacement',/없음/],['conflict','ambiguous_replacement',/여럿/],
  ['partial','late_manifest',/시점 이후/],['partial','missing_manifest',/명세 누락/],['partial','replacement_gap',/수집 누락/]]) {
  const view = changeReplacement(page,{origin:'synthetic',status,reason});
  assert.match(view.title,label);
  assert.deepEqual(view.lines,[]);
}
for (const patch of [{status:'restricted'},{selectedChange:{}},{selectedDeployment:{...before,assetKnownAt:3}},
  {replacementAt:6},{replacementAt:13},{changeState:'fixed'},{rollbackIntent:'yes'},{references:[before]},
  {references:[{...after,serviceSha256:hash('0')}]},{references:[{...after,manifestKnownAt:13}]},
  {count:2,references:[after,{...after,deploymentSha256:hash('a')}]}]) assert.throws(()=>read(patch));
