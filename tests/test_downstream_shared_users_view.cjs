'use strict';
const assert = require('node:assert/strict');
const {sharedUsers} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const pins = {selectedCall:{occurredAt:15,callSourceSha256:hash('a')},origin:'synthetic',knownAt:17,
  side:'after',selectedFailure:{sourceSha256:hash('b')},operationSha256:hash('c'),causation:'unknown'};
const row = {serviceSha256:hash('1'),buildIdentitySha256:hash('2'),deploymentSha256:hash('3'),
  workloadSha256:hash('4'),linkSourceSha256:hash('5'),assetSourceSha256:hash('6'),assetKind:'observed',
  validFrom:15,validUntil:16,assetKnownAt:17,linkKnownAt:11};
const read = (patch={},references=[row]) => sharedUsers({...pins,status:'complete',actualOwnership:'unknown'},
  {...pins,propagation:'unknown',generationSha256:hash('7'),status:'complete',count:references.length,references,...patch}).join(' ');
for (const c of '1234567') assert.ok(read().includes(hash(c)));
assert.match(read(),/장애 전파는 미확인.*유효 기간 15 이상 16 미만/);
assert.match(read({status:'empty'},[]),/확인된 0건/);
assert.match(read({},[row,{...row,deploymentSha256:hash('a'),buildIdentitySha256:hash('b')}]),/확인된 2건/);
for (const [reason,label] of [['shared_mapping_gap',/누락/],['late_shared_mapping',/이후/],['ambiguous_shared_build',/상충/]])
  assert.match(sharedUsers(pins,{origin:'synthetic',status:reason.startsWith('ambiguous')?'conflict':'partial',reason}).join(' '),label);
for (const patch of [{status:'restricted'},{count:2},{propagation:'confirmed'},{knownAt:18},{side:'before'},
  {selectedCall:{...pins.selectedCall,callSourceSha256:hash('b')}},{generationSha256:'bad'},{selectedFailure:{}}])
  assert.throws(()=>read(patch));
for (const patch of [{assetKnownAt:18},{linkKnownAt:18},{validUntil:15},{validFrom:16},{assetKind:'other'},
  {linkSourceSha256:null},{extra:true}]) assert.throws(()=>read({},[{...row,...patch}]));
for (const other of [row,{...row,buildIdentitySha256:hash('e')}]) assert.throws(()=>read({},[row,other]));
