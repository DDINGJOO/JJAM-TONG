'use strict';
const assert = require('node:assert/strict');
const {impactRequests} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = n => n.repeat(64);
const selectedImpact = {deploymentSha256:hash('1'),buildIdentitySha256:hash('2')};
const pins = {origin:'synthetic',selectedEvent:{validFrom:2,validUntil:9,referenceSha256:hash('3')},
  selectedComponent:{versionSha256:hash('4')},validAt:5,knownAt:10,
  propagation:'unknown',execution:'unknown',causation:'unknown',status:'complete'};
const impact = {...pins,references:[{...selectedImpact,deploymentSha256:hash('5')},selectedImpact]};
const ref = {referenceSha256:hash('a'),sourceSha256:hash('b'),occurredAt:4,collectedAt:10};
const data = {...pins,start:4,end:8,selectedImpact,count:1,references:[ref]};
function read(result) {
  const view = {rows:[{lines:[]},{lines:[]}],lines:[]};
  impactRequests(impact,view,result);
  return view;
}
const [other,row] = read(data).rows;
assert.match(other.lines[0],/조회하지/);
assert.match(row.requests.title,/1건/);
for (const value of Object.values(ref)) assert.ok(row.requests.lines.join(' ').includes(value));
assert.match(read({...data,status:'empty',references:[],count:0}).rows[1].requests.title,/0건/);
for (const [reason,label] of [['request_gap',/부분/],['late_request',/이후/],['request_limit',/한도/]])
  assert.match(read({origin:'synthetic',status:'partial',reason}).lines[0],label);
for (const patch of [{status:'restricted'},{knownAt:11},{start:1},{end:5},{selectedComponent:{}},
  {selectedEvent:{}},{selectedImpact:{...selectedImpact,buildIdentitySha256:hash('7')}},
  {selectedImpact:{...selectedImpact,deploymentSha256:hash('8')}},{count:2,references:[ref,ref]}])
  assert.throws(()=>read({...data,...patch}));
for (const patch of [{occurredAt:8},{collectedAt:3},{collectedAt:11},{sourceSha256:'raw'},{extra:1}])
  assert.throws(()=>read({...data,references:[{...ref,...patch}]}));
