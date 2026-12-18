'use strict';
const assert = require('node:assert/strict');
const {recurrenceText, intervalDetails} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const event = {sourceSha256:id(1),referenceSha256:id(2),typeSha256:id(3),classifiedAt:21};
const next = {...event,sourceSha256:id(4),referenceSha256:id(5)};
const report = {selectedFailure:{occurredAt:10},firstRequest:{occurredAt:19},retired:{validUntil:17},knownAt:22,
  selectedEvent:{...event,validFrom:8,validUntil:11,typeSourceSha256:id(6)},
  successorEvents:[{...next,validFrom:19,validUntil:21}]};
const segment = (side,validFrom,validUntil,status,eventIndexes,coverageSources) =>
  ({side,validFrom,validUntil,status,eventIndexes,coverageSources});
const intervals = [
  segment('retired',10,11,'observed',[0],[id(7)]),
  segment('retired',11,17,'unobserved',[],[id(8),id(7)]),
  segment('successor',17,19,'gap',[],[]),
  segment('successor',19,20,'observed',[1],[id(9)])
];
const page = {origin:'synthetic',status:'partial',intervals,events:[event,next],knownAt:22,
  typeSha256:id(3),typeSourceSha256:id(6),sameEvent:'unknown',recovery:'unknown',causation:'unknown'};
const show = patch => intervalDetails(report,{...page,...patch});
const text = show().lines.join(' ');
for (const item of ['교체 전 10초 이상 11초 미만 · 동종 사건 관측','11초 이상 17초 미만 · 동종 사건 미관측',
  '교체 후 17초 이상 19초 미만 · 수집 공백','19초 이상 20초 미만 · 동종 사건 관측',
  '동일 사건 여부와 복구 여부, 장애 원인은 미확인',id(2),id(5),id(8),id(9)]) assert.ok(text.includes(item));
assert.doesNotMatch(text,/0건/);
const change = (i,patch) => intervals.map((r,j) => i === j ? {...r,...patch} : r);
assert.ok(show({status:'complete',intervals:change(2,{coverageSources:[id(9)],status:'unobserved'})}).lines);
for (const patch of [{status:'complete'},{knownAt:23},{typeSha256:id(1)},{recovery:'yes'},
  {events:[event,{...next,classifiedAt:23}]},{events:[event,event]},{intervals:[]},
  ...[{validFrom:12},{validUntil:18},{coverageSources:[]},{eventIndexes:[0]},{eventIndexes:[2]},
    {side:'successor'},{status:'observed'}].map(p=>({intervals:change(1,p)}))]) assert.throws(()=>show(patch));
for (const [status,reason,match] of [['empty',undefined,/없습니다/],['partial','late_event_type',/이후/],
  ['restricted',undefined,/권한/],['unknown','unverified_recurrence',/일치하지/]]) {
  const result = intervalDetails(report,{origin:'synthetic',status,reason});
  assert.match(result.notice,match);
  assert.equal(result.lines,undefined);
}

// Python's default JSON separators are significant for the signed recurrence.
assert.equal(recurrenceText({selectedFailure:{occurredAt:12},events:['a:b,c','가',14]}),
  '{"events": ["a:b,c", "\\uac00", 14], "selectedFailure": {"occurredAt": 12}}');
