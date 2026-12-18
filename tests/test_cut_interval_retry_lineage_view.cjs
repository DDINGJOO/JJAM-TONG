'use strict';
const assert = require('node:assert/strict');
const {retryDetails} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const endpoint = (t,n,g,outcome='failure') => ({occurredAt:t,referenceSha256:id(n),sourceSha256:id(0),
  generationSha256:id(g),outcome});
const first = endpoint(2,1,4), second = endpoint(4,2,4), last = endpoint(6,3,5,'success');
const interval = (...qs) => ({generationSha256:qs[0].generationSha256,
  requests:qs.map(q=>({...q,operationSha256:id(9),collectedAt:q.occurredAt+1}))});
const page = {status:'complete',knownAt:9,intervals:[interval(first,second),interval(last)]};
const make = (prior,following,relation,n) => ({origin:'synthetic',status:'complete',knownAt:9,prior,following,
  relation,recovery:'unknown',causation:'unknown',evidence:[{referenceSha256:id(n),sourceSha256:id(8),knownAt:8}]});
const retry = make(second,last,'retry',6);
const independent = make(first,second,'independent',7);
const show = (converging,other=independent) => {
  const groups = [{},{}];
  const notice = retryDetails(page,{converging,independent:other},groups);
  return {notice,groups};
};
const [a,b] = show(retry).groups[0].links;
assert.match(a.title,/4초 실패 → 6초 재시도/);
assert.match(b.title,/2초 실패 → 4초 독립 요청/);
for (const value of [2,3,4,5,6,8]) assert.ok(a.lines.join(' ').includes(id(value)));
assert.match(a.lines.at(-1),/관계 인지 8초/);
for (const patch of [{generationSha256:id(4)},{referenceSha256:id(2)},{sourceSha256:id(1)},
  {occurredAt:8},{outcome:'failure'}]) assert.throws(()=>show({...retry,following:{...last,...patch}}));
for (const patch of [{knownAt:10},{causation:'known'},{recovery:'yes'},{evidence:[]},{relation:'independent'},
  ...[6,10].map(knownAt=>({evidence:[{...retry.evidence[0],knownAt}]}))]) assert.throws(()=>show({...retry,...patch}));
assert.throws(()=>show(retry,{...retry,relation:'independent'}));
for (const [status,reason,re] of [['restricted',undefined,/권한/],['unknown','missing_retry_evidence',/확인할 수/],
  ['conflict','conflicting_retry_evidence',/상충/],['unknown','late_retry_evidence',/이후/],
  ['unknown','unverified_request_outcomes',/일치하지/]]) {
  const result = show({origin:'synthetic',status,reason});
  assert.match(result.notice,re);
  assert.deepEqual(result.groups,[{},{}]);
}
