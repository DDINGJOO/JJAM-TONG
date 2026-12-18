'use strict';
const assert = require('node:assert/strict');
const {callerSites} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const selectedCaller = {methodSha256:hash('1'),moduleSha256:hash('2'),sourceSha256:hash('3'),collectedAt:2};
const page = {origin:'synthetic',knownAt:4,selectedSegment:{startUnixNano:'1000000001'},
  selectedMethod:{methodSha256:hash('4')},selectedEvent:{referenceSha256:hash('5')},
  selectedRequest:{referenceSha256:hash('6')},selectedImpact:{buildIdentitySha256:hash('7')},
  selectedComponent:{versionSha256:hash('8')},status:'complete',count:2,
  references:[{...selectedCaller,moduleSha256:hash('9')},selectedCaller]};
const site = {locationSha256:hash('a'),sourceSha256:hash('b'),collectedAt:2};
const other = {...site,locationSha256:hash('c'),sourceSha256:hash('d'),collectedAt:4};
const read = patch => callerSites(page,{...page,selectedCaller,references:[site,other],...patch});
assert.match(read().title,/직접 호출자 2 · 호출 지점 2건/);
for (const c of 'abcd') assert.ok(read().lines.some(line => line.endsWith(hash(c))));
assert.match(read({status:'empty',count:0,references:[]}).title,/0건/);
for (const [reason,label] of [['site_gap',/수집 누락/],['site_late',/시점 이후/]])
  assert.match(callerSites(page,{origin:'synthetic',status:'partial',reason}).title,label);
for (const k of ['selectedMethod','selectedCaller','selectedSegment','selectedImpact','selectedRequest','selectedComponent','selectedEvent'])
  assert.throws(()=>read({[k]:{}}));
for (const patch of [{},{collectedAt:1},{collectedAt:5},{locationSha256:'bad'},{sourceSha256:'bad'}])
  assert.throws(()=>read({references:[site,{...site,...patch}]}));
assert.throws(()=>read({status:'restricted'}));
