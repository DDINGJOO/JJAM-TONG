'use strict';
const assert = require('node:assert/strict');
const {segmentAssets} = require('../jjamtong/tools/evidence_web/static/unified.js');
const a = 'a'.repeat(64), b = 'b'.repeat(64);
const request = {occurredAt:13,collectedAt:14,referenceSha256:a,sourceSha256:b,buildSha256:a};
const other = {...request,buildSha256:b};
const pins = {origin:'synthetic',knownAt:16,segment:{start:10,end:15,observedBuilds:[a,b]},
  row:{observed:true},workloadSha256:b,propagation:'unknown',usage:'unknown'};
const page = {...pins,status:'complete',references:[other,request],count:2};
const ref = {assetSha256:b,sourceSha256:a,validFrom:13,validUntil:17,collectedAt:16,
  kind:'declared',ownership:'complete'};
const result = {...pins,request,sharedAssetSha256:a,sharedLinked:false,status:'complete',count:1,references:[ref]};
const view = changes => segmentAssets(page,{request},{...result,...changes},a).join(' ');
assert.match(view({}),/요청 2 · 다른 자산에만 연결됨.*실제 사용과 장애 전파는 미확인/);
assert.ok(view({}).includes('선언 자산 지문 '+b));
assert.ok(view({}).includes('자산 출처 지문 '+a+' · 유효 시각 13 이상 17 미만'));
assert.match(view({sharedLinked:true,references:[{...ref,assetSha256:a,kind:'observed'}]}),/공유 자산과 연결됨.*관측/);
assert.match(view({status:'empty',count:0,references:[]}),/자산 0건/);
assert.match(view({status:'conflict',references:[{...ref,ownership:'conflict'}]}),/자산 소유권 충돌/);
assert.match(segmentAssets(page)[0],/조회하지/);
assert.match(segmentAssets(page,null,{origin:'synthetic',status:'partial',reason:'gap'})[0],/일부만/);
for (const change of [{request:other},{request:{...request,occurredAt:12}},{knownAt:15},{segment:{}},
  {row:{}},{usage:'confirmed'},{sharedLinked:true},{sharedAssetSha256:b},{status:'restricted'},
  {status:'conflict'},{references:[ref,ref],count:2},{count:0},{origin:'recorded'}])
  assert.throws(() => view(change));
for (const change of [{validUntil:13},{validFrom:14},{collectedAt:17},{kind:'other'},
  {sourceSha256:''},{assetSha256:''},{ownership:'conflict'}])
  assert.throws(() => view({references:[{...ref,...change}]}));
