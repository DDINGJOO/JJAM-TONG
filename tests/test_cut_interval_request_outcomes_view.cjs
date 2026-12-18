'use strict';
const assert = require('node:assert/strict');
const {intervalRequests} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const request = (t,n,outcome='failure') => ({sourceSha256:id(1),referenceSha256:id(n),
  operationSha256:id(2),outcome,occurredAt:t,collectedAt:t+1});
const report = {serviceSha256:id(3),retired:{generationSha256:id(4)},successor:{generationSha256:id(5)},
  selectedFailure:request(1,6),firstRequest:request(9,7)};
const events = {status:'complete',knownAt:11,intervals:[1,3,8].map((validFrom,i)=>({
  validFrom,validUntil:[3,8,10][i],side:i===2?'successor':'retired',status:i===1?'unobserved':'observed'
}))};
const rows = events.intervals.map(({status,...row},i)=>({...row,...report[row.side],eventStatus:status,
  coverageSources:[id(0)],status:'complete',requests:[[report.selectedFailure],
    [request(4,8),request(6,9,'success')],[report.firstRequest]][i]}));
const page = {origin:'synthetic',status:'complete',serviceSha256:id(3),knownAt:11,
  intervals:rows,recovery:'unknown',causation:'unknown'};
const show = (patch={},changes={},segments=events) => intervalRequests(report,segments,
  {...page,intervals:[rows[0],{...rows[1],...patch},rows[2]],...changes});
const [old,mid,next] = show().groups;
assert.match(mid.title,/3초 이상 8초 미만 · 동종 사건 미관측 · 요청 2건/);
for (const text of ['성공','실패',id(8),id(9),id(1),id(0)]) assert.ok(mid.lines.join(' ').includes(text));
assert.ok(old.lines[0].includes(id(4)) && next.lines[0].includes(id(5)));
assert.match(show({requests:[],status:'empty'}).groups[1].title,/요청 0건/);
const gap = show({requests:[],status:'gap',coverageSources:[]},{status:'partial'}).groups[1];
assert.match(gap.title,/요청 수집 공백/);
assert.doesNotMatch(gap.title,/0건/);
assert.match(show({eventStatus:'gap'},{status:'partial'},{...events,status:'partial',
  intervals:events.intervals.map((v,i)=>i===1?{...v,status:'gap'}:v)}).groups[1].title,/사건 수집 공백 · 요청 2건/);
for (const patch of [{validUntil:9},{side:'successor'},{generationSha256:id(5)},{eventStatus:'observed'},
  {coverageSources:[]},{requests:[]},{requests:[request(8,8)]},{requests:[request(4,6)]},
  {requests:[request(5,8,'other')]},{requests:[{...request(7,8),collectedAt:12}]}])
  assert.throws(()=>show(patch));
for (const patch of [{serviceSha256:id(4)},{knownAt:12},{recovery:'complete'},{status:'partial'},
  {intervals:[{...rows[0],requests:[request(1,0)]},...rows.slice(1)]}]) assert.throws(()=>show({},patch));
for (const [status,reason,re] of [['restricted',undefined,/권한/],['partial','late_interval_request',/이후/],
  ['unknown','unverified_event_intervals',/일치하지/],['partial','request_binding_mismatch',/세대/]]) {
  const view = intervalRequests(report,events,{origin:'synthetic',status,reason});
  assert.match(view.notice,re);
  assert.equal(view.groups,undefined);
}
