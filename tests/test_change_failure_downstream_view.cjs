'use strict';
const assert = require('node:assert/strict');
const {failureCalls} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const failure = {outcome:'failure',occurredAt:7,collectedAt:8,referenceSha256:hash('a'),sourceSha256:hash('b')};
const page = {origin:'synthetic',status:'complete',operationSha256:hash('0'),knownAt:12,
  before:{references:[failure]},after:{references:[]}};
const ref = {assetKind:'declared',assetKnownAt:10,linkKnownAt:8,occurredAt:7,collectedAt:9,
  assetSha256:hash('1'),assetSourceSha256:hash('2'),buildIdentitySha256:hash('3'),callSha256:hash('4'),
  callSourceSha256:hash('5'),deploymentSha256:hash('6'),linkSourceSha256:hash('7'),
  serviceSha256:hash('8'),workloadSha256:hash('9')};
const result = {origin:'synthetic',status:'complete',knownAt:12,operationSha256:hash('0'),causation:'unknown',
  count:1,side:'before',selectedFailure:{...failure},references:[ref]};
const read = patch => failureCalls(page,{...result,...patch});
assert.equal(read().failure,failure);
const text = read().lines.join(' ');
for (const c of '123456789ab') assert.ok(text.includes(hash(c)));
assert.match(text,/원인은 미확인.*발생 7 · 수집 9/);
assert.match(read({status:'empty',references:[],count:0}).title,/확인된 0건/);
for (const [status,reason,label] of [['partial','downstream_gap',/누락/],['partial','late_call',/이후/],
  ['conflict','ambiguous_mapping',/상충/]]) {
  const view = failureCalls(page,{origin:'synthetic',status,reason});
  assert.match(view.notice,label);
  assert.equal(view.failure,undefined);
}
for (const patch of [{side:'after'},{status:'restricted'},{selectedFailure:{...failure,sourceSha256:hash('e')}},
  {operationSha256:hash('c')},{count:2},{knownAt:11},{count:2,references:[ref,ref]}])
  assert.throws(()=>read(patch));
for (const patch of [{assetSha256:''},{callSourceSha256:'x'},{occurredAt:8},{collectedAt:6},{linkKnownAt:13},{extra:true}])
  assert.throws(()=>read({references:[{...ref,...patch}]}));
