'use strict';
const assert = require('node:assert/strict');
const {changeOutcomes} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const page = {origin:'synthetic',status:'complete',deploymentAt:5,replacementAt:8,knownAt:12,
  selectedDeployment:{deploymentSha256:hash('a')}};
const row = {occurredAt:7,collectedAt:9,outcome:'failure',referenceSha256:hash('1'),sourceSha256:hash('2')};
const before = {start:4,end:8,success:0,failure:1,references:[row]};
const after = {start:8,end:13,success:1,failure:0,references:[{...row,sourceSha256:hash('3'),occurredAt:8,outcome:'success'}]};
const read = patch => changeOutcomes(page,{...page,operationSha256:hash('b'),before,after,...patch});
const lines = read().lines.join(' ');
assert.match(lines,/교체 전 .*실패 1건.*발생 7 · 수집 9.*교체 후 .*성공 1건/);
for (const c of '123b') assert.ok(lines.includes(hash(c)));
assert.match(read({status:'empty',before:{...before,failure:0,references:[]},
  after:{...after,success:0,references:[]}}).title,/확인된 0건/);
for (const [status,reason,label] of [['partial','outcome_gap',/누락/],['partial','late_outcome',/시점 이후/],
  ['conflict','conflicting_outcome',/서로 다릅니다/]]) {
  const view = changeOutcomes(page,{origin:'synthetic',status,reason});
  assert.match(view.title,label);
  assert.deepEqual(view.lines,[]);
}
for (const patch of [{status:'restricted'},{selectedDeployment:{}},{status:'empty'},{before:{...before,failure:0}},
  {after:{...after,start:7}},{operationSha256:'broken'},
  {after:{...after,references:[{...after.references[0],sourceSha256:row.sourceSha256}]}}]) assert.throws(()=>read(patch));
for (const patch of [{occurredAt:8},{collectedAt:6},{collectedAt:13},{outcome:'other'},{sourceSha256:''}])
  assert.throws(()=>read({before:{...before,references:[{...row,...patch}]}}));
