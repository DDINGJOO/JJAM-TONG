'use strict';
const assert = require('node:assert/strict');
const {segmentRequests} = require('../jjamtong/tools/evidence_web/static/unified.js');
const a = 'a'.repeat(64), b = 'b'.repeat(64);
const segment = {start:3,end:7,state:'overlap',observedBuilds:[a,b]};
const history = {row:{observed:true},knownAt:9,observation:{workloadSha256:b}};
const ref = {occurredAt:3,collectedAt:9,referenceSha256:'d'.repeat(64),buildSha256:a,sourceSha256:b};
const result = {origin:'synthetic',status:'complete',count:2,usage:'unknown',propagation:'unknown',
  row:history.row,knownAt:9,workloadSha256:b,segment,references:[ref,{...ref,buildSha256:b}]};
const view = changes => segmentRequests(history,segment,{...result,...changes});
const lines = view({});
assert.match(lines[0],/2건/);
assert.ok(lines[1].includes('빌드 지문 '+a) && lines[2].includes('빌드 지문 '+b));
assert.ok(lines[1].includes('출처 지문 '+b) && lines[1].includes('발생 시각 3 · 수집 시각 9'));
assert.match(view({count:0,references:[]})[0],/0건/);
assert.match(segmentRequests(history,segment)[0],/조회하지/);
assert.match(segmentRequests(history,segment,{origin:'synthetic',status:'partial',reason:'gap'})[0],/일부/);
for (const change of [{row:{}},{knownAt:8},{count:1},{workloadSha256:a},{status:'restricted'},
  {segment:{...segment,end:8}},{usage:'confirmed'},{origin:'actual'}])
  assert.throws(() => view(change));
for (const change of [{collectedAt:2},{collectedAt:10},{occurredAt:7},{occurredAt:2},
  {buildSha256:'c'.repeat(64)},{sourceSha256:''},{referenceSha256:'bad'},{extra:1}])
  assert.throws(() => view({count:1,references:[{...ref,...change}]}));
