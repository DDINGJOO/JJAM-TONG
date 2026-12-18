'use strict';
const assert = require('node:assert/strict');
const {componentCallLines} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const inventory = n => ({referenceSha256:id(n),included:true,versionsSha256:[id(n+2)]});
const versions = {status:'complete',knownAt:30,prior:inventory(1),following:inventory(2)};
const paths = {prior:{occurredAt:5,validUntil:11},following:{occurredAt:13,validUntil:28}};
const row = (n,t) => ({referenceSha256:id(n),included:true,observation:'observed',calls:[
  {startedAt:t,endedAt:t+2,knownAt:t+3,sourceSha256:id(7),referenceSha256:id(n+4),versionSha256:id(n+2)}]});
const page = {origin:'synthetic',status:'complete',knownAt:30,componentVersionsSha256:id(0),
  prior:row(1,7),following:row(2,20),causation:'unknown',recovery:'unknown'};
const show = patch => componentCallLines({...page,...patch},versions,paths).lines.join(' ');
const text = show();
assert.match(text,/선행 실패.*7–9초.*인지 10초.*재시도.*20–22초.*인지 23초/);
for (const n of [3,4,5,6,7]) assert.ok(text.includes(id(n)));
const empty = r => ({...r,observation:'unobserved',calls:[]});
assert.match(show({prior:empty(page.prior)}),/포함 · 호출 미관측.*재시도 · 호출 관측/);
assert.equal(show({prior:empty(page.prior),following:empty(page.following)}).match(/미관측/g).length,2);
for (const patch of [{startedAt:12},{endedAt:29},{knownAt:31},{knownAt:21},{versionSha256:id(3)},
  {sourceSha256:'x'},{referenceSha256:id(5)}])
  assert.throws(()=>show({following:{...page.following,calls:[{...page.following.calls[0],...patch}]}}));
for (const patch of [{status:'restricted'},{knownAt:29},{causation:'confirmed'},{prior:page.following},
  {prior:{...page.prior,calls:[]}}, {prior:{...page.prior,included:false}}]) assert.throws(()=>show(patch));
for (const [status,reason,pattern] of [['partial','component_call_gap',/공백/],['restricted',null,/권한/],
  ['conflict','conflicting_component_call',/상충/],['unknown','unverified_component_versions',/일치하지/]]) {
  const result = componentCallLines({origin:'synthetic',status,reason});
  assert.match(result.notice,pattern);
  assert.equal(result.lines,undefined);
}
