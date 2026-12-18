'use strict';
const assert = require('node:assert/strict');
const {methodCallers} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const pins = {origin:'synthetic',selectedEvent:{referenceSha256:hash('a')},
  selectedComponent:{versionSha256:hash('b')},selectedImpact:{buildIdentitySha256:hash('c')},
  selectedRequest:{referenceSha256:hash('d')},start:1,end:3,knownAt:4,validAt:2,
  selectedSegment:{referenceSha256:hash('e'),startUnixNano:'1000000001'},
  execution:'unknown',propagation:'unknown',causation:'unknown'};
const row = {methodSha256:hash('1'),moduleSha256:hash('2'),sourceSha256:hash('3'),collectedAt:3};
const selectedMethod = {...row,methodSha256:hash('4'),mapping:'unknown',locations:[]};
const page = {...pins,references:[{...selectedMethod,moduleSha256:hash('9')},selectedMethod]};
const read = patch => methodCallers(page,{...pins,selectedMethod,count:2,status:'complete',
  references:[row,{...row,moduleSha256:hash('5')}],...patch});
assert.match(read().title,/메서드 2 · 직접 호출자 2건/);
for (const c of '12345') assert.ok(read().lines.some(line => line.endsWith(hash(c))));
assert.match(read({count:0,references:[],status:'empty'}).title,/0건/);
assert.match(methodCallers(page,{origin:'synthetic',status:'partial',reason:'call_gap'}).title,/관계 수집 누락/);
for (const k of ['selectedMethod','selectedSegment','selectedEvent','selectedComponent','selectedImpact','selectedRequest'])
  assert.throws(()=>read({[k]:{}}));
for (const patch of [{},{collectedAt:1},{collectedAt:5},{sourceSha256:'bad'}])
  assert.throws(()=>read({references:[row,{...row,...patch}]}));
assert.throws(()=>read({status:'restricted'}));
