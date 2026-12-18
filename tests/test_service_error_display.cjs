'use strict';
const assert = require('node:assert/strict');
const {matchingSpanLabel} = require('../jjamtong/tools/evidence_web/static/unified.js');

const first = {traceId:'123456789012-a', spanCount:3};
const second = {traceId:'123456789012-b', spanCount:2};
const counts = {[second.traceId]:0, [first.traceId]:3};
assert.equal(matchingSpanLabel(first, counts), '일치 구간 3개 중 오류 3개');
assert.equal(matchingSpanLabel(second, counts), '일치 구간 2개 중 오류 0개');
assert.equal(matchingSpanLabel(first, {[first.traceId]:1}), '일치 구간 3개 중 오류 1개');

for (const missing of [undefined, null, {[second.traceId]:1}, Object.create(counts)]) {
  assert.equal(matchingSpanLabel(first, missing), '일치 구간 3개 중 오류 미확인');
}
for (const value of [null, '1', false, -1, 0.5, 4]) {
  assert.equal(matchingSpanLabel(first, {[first.traceId]:value}), '일치 구간 3개 중 오류 미확인');
}
assert.equal(matchingSpanLabel({...second, spanCount:0}, counts), '일치 구간 수와 오류 수 미확인');
assert.equal(matchingSpanLabel({traceId:'0', spanCount:1}, [1]), '일치 구간 1개 중 오류 미확인');
