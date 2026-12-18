'use strict';
const assert = require('node:assert/strict');
const {requestTeams} = require('../jjamtong/tools/evidence_web/static/unified.js');
const a = 'a'.repeat(64), b = 'b'.repeat(64);
const request = {occurredAt:9,collectedAt:10,buildSha256:a,referenceSha256:b,sourceSha256:a};
const pins = {origin:'synthetic',knownAt:12,usage:'unknown',propagation:'unknown',
  workloadSha256:b,row:{observed:true},segment:{start:7,end:11,observedBuilds:[a,b]}};
const page = {...pins,status:'complete',count:2,references:[{...request,buildSha256:b},request]};
const claim = {teamSha256:b,sourceSha256:a,validFrom:9,validUntil:11,collectedAt:12};
const view = changes => requestTeams(page,{...pins,request,status:'reported',deploymentTeams:[claim],...changes});
const normal = view({}).join(' ');
assert.match(normal,/담당 보고 · 요청 2/);
assert.match(normal,/9 이상 11 미만/);
assert.ok(normal.includes('담당 팀 지문 '+b) && normal.includes('담당 출처 지문 '+a));
const conflict = view({status:'conflict',deploymentTeams:[claim,{...claim,teamSha256:a,sourceSha256:b}]});
assert.match(conflict[0],/담당 충돌/);
for (const source of [a,b]) assert.ok(conflict.includes('담당 출처 지문 '+source));
assert.match(requestTeams(page)[0],/조회하지/);
assert.match(requestTeams(page,{origin:'synthetic',status:'unknown',reason:'missing_team_at_cutoff'})[0],/근거가 없습니다/);
assert.match(requestTeams(page,{origin:'synthetic',status:'partial',reason:'gap'})[0],/수집 공백/);
for (const change of [{knownAt:11},{row:{}},{segment:{}},{workloadSha256:a},{status:'restricted'},
  {request:{...request,buildSha256:'c'.repeat(64)}},{request:{...request,occurredAt:8}},
  {status:'conflict'},{deploymentTeams:[claim,claim]},{origin:'recorded'}])
  assert.throws(() => view(change));
for (const change of [{validUntil:9},{validFrom:10},{collectedAt:13},{teamSha256:''},{sourceSha256:'bad'}])
  assert.throws(() => view({deploymentTeams:[{...claim,...change}]}));
