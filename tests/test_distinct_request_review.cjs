'use strict';
const assert = require('node:assert/strict');
const {compareJoinFiles, distinctRequestLines} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const trace = (c,n) => ({traceSha256:hash(c),spanCount:n,startUnixNano:String(n),endUnixNano:String(n+1)});
const file = (c,traces,status='matched') => ({origin:'recorded',digest:hash(c),stored:{
  status,traces,buildSha256:hash('1'),sourceSha256:hash('2'),logSha256:hash(c)
}});
const first = file('3',[trace('a',1),trace('b',3)]);
const second = file('4',[trace('b',6),trace('c',7)],'partial');
const review = (a,b,right=second) =>
  distinctRequestLines(compareJoinFiles(first,right),hash(a),hash(b)).join('\n');
const result = review('a','b');
assert.match(result,/구간 1개 · 1 ~ 2/);
assert.match(result,/재수집본 \(부분 수집\)/);
assert.match(result,/구간 6개 · 6 ~ 7/);
assert.doesNotMatch(result,/구간 3개/);
for (const c of '1234ab') assert.ok(result.includes(hash(c)));
assert.match(review('b','b'),/다른 요청을 선택/);
assert.match(review('c','a'),/하나씩 선택/);
assert.match(review('a','b',file('5',[],'unresolved')),/별도 표본/);
assert.throws(() => compareJoinFiles(first,{...second,stored:{...second.stored,buildSha256:hash('9')}}),/빌드 불일치/);
