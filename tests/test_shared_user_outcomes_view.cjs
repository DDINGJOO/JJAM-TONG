'use strict';
const assert = require('node:assert/strict');
const {peerOutcomes} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const peer = {deploymentSha256:hash('a'),assetSourceSha256:hash('b')};
const users = {origin:'synthetic',selectedCall:{occurredAt:7},knownAt:10,generationSha256:hash('c'),
  status:'complete',references:[{...peer,deploymentSha256:hash('d')},peer],count:2};
const request = {occurredAt:7,collectedAt:10,operationSha256:hash('e'),sourceSha256:hash('f'),
  referenceSha256:hash('1'),outcome:'failure'};
const result = {...users,selectedPeer:peer,success:1,failure:1,duplicates:1,
  references:[request,{...request,sourceSha256:hash('2'),outcome:'success'}]};
const read = patch => peerOutcomes(users,{...result,...patch});
assert.match(read().title,/공유 배포 2 · 시각 7/);
const text = read().lines.join(' ');
assert.match(text,/성공 1건 · 실패 1건.*장애 전파를 판단할 수 없습니다/);
for (const c of 'aef12') assert.ok(text.includes(hash(c)));
assert.match(read({references:[],count:0,success:0,failure:0,duplicates:0,status:'empty'}).lines[0],/확인된 0건/);
for (const [reason,label] of [['peer_outcome_gap',/수집되지/],['late_peer_outcome',/이후/],
  ['conflicting_peer_outcome',/상충/]]) {
  const view = peerOutcomes(users,{origin:'synthetic',status:reason.startsWith('conflicting')?'conflict':'partial',reason});
  assert.match(view.notice,label);
  assert.equal(view.lines,undefined);
}
for (const patch of [{status:'restricted'},{generationSha256:hash('d')},{selectedPeer:{...peer,assetSourceSha256:hash('6')}},
  {knownAt:11},{failure:2},{success:0},{count:3},{references:[request,request]},{duplicates:-1}])
  assert.throws(()=>read(patch));
for (const patch of [{occurredAt:8},{collectedAt:6},{collectedAt:11},{sourceSha256:'bad'},{body:true},{outcome:'ok'}])
  assert.throws(()=>read({references:[{...request,...patch},result.references[1]]}));
