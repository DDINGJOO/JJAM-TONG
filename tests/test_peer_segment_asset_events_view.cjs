'use strict';
const assert = require('node:assert/strict');
const {assetEvents} = require('../jjamtong/tools/evidence_web/static/unified.js');
const sourceSha256 = 'a'.repeat(64), referenceSha256 = 'b'.repeat(64);
const pins = {origin:'synthetic',knownAt:17,request:{occurredAt:11},row:{deploymentSha256:sourceSha256},
  workloadSha256:sourceSha256,segment:{start:10,end:14},selectedAsset:{assetSha256:referenceSha256},
  usage:'unknown',propagation:'unknown'};
const event = {knownAt:17,validFrom:11,validUntil:13,referenceSha256,sourceSha256};
const view = changes => assetEvents({...pins,ownerClaims:[]},
  {...pins,status:'complete',count:1,references:[event],causation:'unknown',...changes});
const page = view({});
assert.match(page.title,/1건/);
assert.ok(page.lines.includes('사건 지문 '+referenceSha256));
assert.ok(page.lines.includes('사건 출처 지문 '+sourceSha256));
assert.match(page.lines.join(' '),/원인은 미확인.*인지 시각 17/);
assert.match(view({count:0,references:[],status:'empty'}).title,/조회 범위 내 0건/);
for (const reason of ['gap','event_limit','conflicting_event'])
  assert.match(assetEvents(pins,{origin:'synthetic',status:'partial',reason}).title,/일부/);
for (const change of [{request:{}},{selectedAsset:{}},{row:{}},{segment:{}},{workloadSha256:referenceSha256},
  {status:'partial'},{status:'restricted'},{status:'empty'},{count:0},{knownAt:18},{origin:'recorded'},
  {causation:'confirmed'},{references:[event,event],count:2}]) assert.throws(()=>view(change));
for (const change of [{knownAt:18},{knownAt:10},{validUntil:11},{validFrom:12},{sourceSha256:''},
  {referenceSha256:'x'},{extra:true}]) assert.throws(()=>view({references:[{...event,...change}]}));
const second = {...event,sourceSha256:referenceSha256};
assert.match(view({count:2,references:[event,second]}).title,/2건/);
