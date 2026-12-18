'use strict';
const assert = require('node:assert/strict');
const {siteChanges} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const selectedSite = {locationSha256:hash('1'),sourceSha256:hash('2'),collectedAt:4};
const page = {origin:'synthetic',knownAt:8,causation:'unknown',selectedCaller:{methodSha256:hash('3')},
  selectedImpact:{buildIdentitySha256:hash('4')},count:2,status:'complete',
  references:[{...selectedSite,locationSha256:hash('5')},selectedSite]};
const changeManifest = {sourceSha256:hash('6'),collectedAt:5};
const first = {changeSha256:hash('a'),sourceSha256:hash('b'),collectedAt:6};
const second = {changeSha256:hash('c'),sourceSha256:hash('d'),collectedAt:8};
const read = patch => siteChanges(page,{...page,selectedSite,changeManifest,references:[first,second],...patch});
assert.match(read().title,/호출 지점 2 .*변경 2건/);
for (const c of '6abcd') assert.ok(read().lines.some(line=>line.endsWith(hash(c))));
assert.match(read({count:0,status:'empty',references:[]}).title,/변경 0건/);
for (const [reason,label] of [['change_manifest_gap',/명세 누락/],['change_gap',/수집 누락/],
  ['change_late',/시점 이후/],['change_manifest_late',/시점 이후/]]) {
  assert.match(siteChanges(page,{origin:'synthetic',status:'partial',reason}).title,label);
}
for (const patch of [{selectedSite:{}},{selectedCaller:{}},{selectedImpact:{}},{status:'restricted'},
  {causation:'confirmed'},{changeManifest:{...changeManifest,collectedAt:9}},{changeManifest:null},
  {references:[first,first]},{references:[first,{...second,sourceSha256:'bad'}]}])
  assert.throws(()=>read(patch));
