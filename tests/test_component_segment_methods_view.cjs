'use strict';
const assert = require('node:assert/strict');
const {segmentMethods} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const pins = {origin:'synthetic',status:'complete',selectedEvent:{referenceSha256:hash('a')},
  selectedComponent:{versionSha256:hash('b')},selectedImpact:{buildIdentitySha256:hash('c')},
  selectedRequest:{referenceSha256:hash('d')},start:1,end:3,knownAt:4,validAt:2,
  execution:'unknown',propagation:'unknown',causation:'unknown'};
const selectedSegment = {referenceSha256:hash('e'),startUnixNano:'1000000001',longest:true};
const page = {...pins,references:[{...selectedSegment,referenceSha256:hash('f')},selectedSegment]};
const loc = {locationSha256:hash('1'),sourceSha256:hash('2'),knownAt:4};
const method = {collectedAt:2,locations:[loc],mapping:'matched',methodSha256:hash('3'),
  moduleSha256:hash('4'),sourceSha256:hash('5')};
const read = patch => segmentMethods(page,{...pins,selectedSegment,count:1,references:[method],...patch});
assert.equal(read().index,1);
for (const c of '12345') assert.ok(read().lines.some(line => line.endsWith(hash(c))));
for (const [mapping,locations,label] of [['unknown',[],/미확인/],['conflict',[loc,{...loc,locationSha256:hash('6')}],/충돌/]]) {
  const result = read({status:'partial',references:[{...method,mapping,locations}]});
  assert.match(result.lines.join(' '),label);
  assert.ok(result.lines.includes('메서드 지문 '+method.methodSha256));
}
assert.match(read({status:'empty',count:0,references:[]}).title,/0건/);
assert.match(segmentMethods(page,{origin:'synthetic',status:'partial',reason:'method_gap'}).title,/누락/);
for (const key of ['selectedSegment','selectedEvent','selectedRequest','selectedImpact','selectedComponent'])
  assert.throws(()=>read({[key]:{}}));
for (const patch of [{locations:[]},{collectedAt:1},{moduleSha256:'bad'},{locations:[{...loc,knownAt:5}]}])
  assert.throws(()=>read({references:[{...method,...patch}]}));
assert.throws(()=>read({status:'restricted'}));
