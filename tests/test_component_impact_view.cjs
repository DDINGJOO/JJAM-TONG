'use strict';
const assert = require('node:assert/strict');
const {componentImpact} = require('../jjamtong/tools/evidence_web/static/unified.js');
const h = n => n.repeat(64);
const part = {nameSha256:h('a'),versionSha256:h('b'),sourceSha256:h('c'),knownAt:5};
const selectedEvent = {referenceSha256:h('d'),knownAt:6};
const page = {status:'complete',selectedEvent,components:[part],request:{occurredAt:3},knownAt:7,
  row:{deploymentSha256:h('1'),serviceSha256:h('2')},selectedAsset:{assetSha256:h('3')}};
const ref = {deploymentSha256:h('4'),serviceSha256:h('5'),assetSha256:h('3'),assetKind:'observed',
  workloadSha256:h('6'),buildIdentitySha256:h('7'),manifestSourceSha256:h('8'),manifestKnownAt:5,
  linkSourceSha256:h('9'),linkKnownAt:6,assetSourceSha256:h('0'),assetKnownAt:7};
const other = {...ref,deploymentSha256:h('e'),assetSha256:h('f'),assetKind:'declared'};
const result = {origin:'synthetic',status:'complete',selectedEvent,selectedComponent:part,
  validAt:3,knownAt:7,execution:'unknown',propagation:'unknown',causation:'unknown',count:2,references:[ref,other]};
const view = patch => componentImpact(page,{...result,...patch});
const [one,two] = view({}).rows;
assert.match(one.title,/공유 자산/);
assert.match(two.title,/다른 자산/);
for (const base of ['link','manifest','asset'])
  assert.ok(one.lines.some(s=>s.includes(ref[base+'SourceSha256']+' · 인지 시각 '+ref[base+'KnownAt'])));
assert.match(view({status:'empty',count:0,references:[]}).title,/0건/);
for (const [reason,label] of [['impact_gap',/부분/],['late_manifest',/이후/],['missing_asset',/누락/]]) {
  const partial = componentImpact(page,{origin:'synthetic',status:'partial',reason});
  assert.match(partial.title,label);
  assert.deepEqual(partial.rows,[]);
}
for (const patch of [{selectedEvent:{}},{selectedComponent:{...part,versionSha256:h('e')}},
  {validAt:4},{knownAt:6},{execution:'confirmed'},{count:1},{status:'restricted'},
  {references:[ref,ref]}, {references:[other,{...ref,...page.row}]}])
  assert.throws(()=>view(patch));
for (const patch of [{assetKnownAt:8},{manifestKnownAt:-1},{linkKnownAt:true},{workloadSha256:'raw'},
  {assetKind:'unknown'},{extra:1}]) assert.throws(()=>view({references:[{...ref,...patch},other]}));
