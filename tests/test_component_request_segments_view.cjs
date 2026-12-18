'use strict';
const assert = require('node:assert/strict');
const {requestSegments} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = x => x.repeat(64);
const selectedRequest = {occurredAt:1700000000, collectedAt:1700000001,referenceSha256:hash('a'),sourceSha256:hash('b')};
const pins = {origin:'synthetic',status:'complete',selectedEvent:{referenceSha256:hash('c')},
  selectedImpact:{deploymentSha256:hash('d'),buildIdentitySha256:hash('e')},selectedComponent:{versionSha256:hash('f')},
  start:1700000000,end:1700000002,knownAt:1700000001,validAt:1700000000,
  execution:'unknown',propagation:'unknown',causation:'unknown'};
const page = {...pins,references:[selectedRequest]};
const references = [2,1,2].map((n,i)=>({referenceSha256:hash(String(i)),sourceSha256:hash('7'),
  startUnixNano:'1700000000000000001',endUnixNano:String(1700000000000000001n+BigInt(n)),
  collectedAt:pins.knownAt,durationNs:String(n),longest:n===2}));
const read = patch => requestSegments(page,{...pins,count:3,references,selectedRequest,...patch});
assert.deepEqual(read().lines.filter(x=>x.startsWith('최장')),Array(2).fill('최장 관측 구간 · 2나노초'));
assert.match(read({status:'empty',count:0,references:[]}).title,/0건/);
for (const reason of ['trace_gap','incomplete_trace','late_segment'])
  assert.match(requestSegments(page,{origin:'synthetic',status:'partial',reason}).title,/미확인/);
for (const patch of [{longest:false},{durationNs:'1'},{startUnixNano:1},{collectedAt:1700000002},
  {referenceSha256:hash('1')},{sourceSha256:'invalid'}])
  assert.throws(()=>read({references:[{...references[0],...patch},...references.slice(1)]}));
for (const patch of [{selectedEvent:{}},{selectedRequest:{...selectedRequest,sourceSha256:hash('9')}},
  {selectedImpact:{...pins.selectedImpact,buildIdentitySha256:hash('0')}},{status:'restricted'}])
  assert.throws(()=>read(patch));
