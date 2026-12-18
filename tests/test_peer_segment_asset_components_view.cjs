'use strict';
const assert = require('node:assert/strict');
const {componentViews} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = digit => digit.repeat(64);
const source = {sourceSha256:hash('a'),knownAt:9};
const selectedEvent = {...source,referenceSha256:hash('b'),validFrom:3,validUntil:12};
const pins = {origin:'synthetic',knownAt:10,causation:'unknown',request:{occurredAt:8}};
const events = {...pins,status:'complete',count:1,references:[selectedEvent]};
const part = {...source,nameSha256:hash('c'),versionSha256:hash('d')};
const page = {...pins,status:'complete',execution:'unknown',selectedEvent,count:1,
  components:[part],manifests:[source]};
const view = (changes,first=page) => componentViews([events,events],[first,{...page,...changes}])[1];
assert.match(view({}).lines.join(' '),/같습니다/);
const changed = {...part,versionSha256:hash('e')};
const result = view({components:[changed]});
assert.match(result.lines.join(' '),/다릅니다/);
assert.ok(result.lines.includes('버전 지문 '+changed.versionSha256));
assert.ok(result.lines.includes('출처 지문 '+source.sourceSha256+' · 인지 시각 9'));
const other = {...changed,nameSha256:hash('f')};
assert.doesNotMatch(view({components:[other]}).lines.join(' '),/버전 목록/);
const multiple = {...page,count:2,components:[part,changed]};
assert.match(view({count:2,components:[changed,part]},multiple).lines.join(' '),/같습니다/);
assert.match(view({status:'empty',components:[],count:0}).title,/0건/);
for (const [status,reason,label] of [['unknown','late_manifest',/이후/],['unknown','missing_manifest',/누락/],
  ['partial','manifest_gap',/부분/]]) {
  const gap = {origin:'synthetic',status,reason};
  assert.match(componentViews([events,events],[page,gap])[1].title,label);
  assert.doesNotMatch(view({},gap).lines.join(' '),/버전 목록/);
}
for (const bad of [{status:'restricted'},{selectedEvent:{...selectedEvent,knownAt:8}},{count:0},
  {request:{}},{manifests:[]},{execution:'confirmed'},{components:[part,part],count:2},
  {components:[{...part,sourceSha256:hash('f')}]},{manifests:[{...source,knownAt:11}]},
  {components:[{...part,versionSha256:'raw'}]}]) assert.throws(()=>view(bad));
