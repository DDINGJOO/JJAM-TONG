'use strict';
const assert = require('node:assert/strict');
const {buildTimeline} = require('../jjamtong/tools/evidence_web/static/unified.js');
const pins = {origin:'synthetic',request:{occurredAt:5},knownAt:10,row:{observed:true}};
const current = {kind:'observed',validFrom:5,validUntil:7,collectedAt:8,
  buildSha256:'a'.repeat(64),sourceSha256:'c'.repeat(64)};
const observation = {...current,workloadSha256:'d'.repeat(64)};
const page = {...pins,evidence:[observation],status:'match',reason:null,observedBuilds:[current.buildSha256]};
const old = {...current,validFrom:2,validUntil:5,buildSha256:'b'.repeat(64)};
const segment = (start,end,state,...observedBuilds) => ({start,end,state,observedBuilds});
const history = {...pins,observation,start:2,end:8,evidence:[old,current],status:'match',reason:null,
  segments:[segment(2,5,'observed',old.buildSha256),segment(5,7,'replacement',current.buildSha256),
    segment(7,8,'unobserved')]};
function view(value) {
  const group = {lines:[],builds:[{lines:[],caption:'관측'}]};
  buildTimeline(page,value,group);
  return group;
}
const rows = view(history).builds[0].segments;
assert.match(rows[0].caption,/요청 전/);
assert.match(rows[1].caption,/요청 시점.*교체/);
assert.ok(rows[1].lines[0].includes(current.sourceSha256));
assert.match(rows[2].caption,/요청 후.*미관측/);
const overlap = {...history,evidence:[{...old,validUntil:7},current],
  segments:[history.segments[0],segment(5,7,'overlap',current.buildSha256,old.buildSha256),history.segments[2]]};
assert.match(view(overlap).builds[0].segments[1].caption,/동시 관측/);
const before = {...history,end:5,status:'unknown',reason:'declaration_only',
  evidence:[{...old,kind:'declared'}],segments:[segment(2,5,'declaration_only')]};
assert.match(view(before).builds[0].segments[0].caption,/선언만/);
assert.match(view({...before,evidence:[],reason:'no_link',segments:[segment(2,5,'unobserved')]})
  .builds[0].segments[0].caption,/미관측/);
assert.match(view({origin:'synthetic',status:'partial',reason:'gap'}).lines[0],/일부/);
for (const change of [{observation:{...observation,kind:'declared'}},{row:{observed:false}},
  {status:'restricted'},{segments:overlap.segments},{segments:[]},{end:9},
  {evidence:[old,{...current,collectedAt:11}]},{evidence:[old,{...current,sourceSha256:'bad'}]}])
  assert.throws(() => view({...history,...change}));
