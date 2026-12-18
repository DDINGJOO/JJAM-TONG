'use strict';
const assert = require('node:assert/strict');
const {siblingEventDetails} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const pin = n => ({sourceSha256:id(1),referenceSha256:id(n)});
const event = {...pin(2),validFrom:4,validUntil:6,knownAt:5};
const refs = ['success','failure'].map((outcome,i)=>({...pin(3+i),outcome,occurredAt:4+i,
  spans:[{...pin(5+i),startUnixNano:String((4+i)*1e9),endUnixNano:String((4+i)*1e9),error:!!i}]}));
const row = {deploymentSha256:id(7),generationSha256:id(8),assetSha256:id(9),
  workloadSha256:id(2),buildIdentitySha256:id(3),side:'after',references:refs};
const base = {origin:'synthetic',status:'complete',knownAt:6,deployments:[row]};
const page = (a=[event],b=[event]) => ({...base,relation:'time_overlap',status:a.length+b.length?'complete':'empty',
  deployments:[{...row,references:refs.map((ref,i)=>({...ref,spans:[{...ref.spans[0],events:i?b:a}]}))}]});
const show = doc => siblingEventDetails(base,doc).get('after:'+id(7));
const [notice,card] = show(page());
assert.match(notice,/사건 1건.*원인은 미확인/);
assert.match(card.title,/연결 호출 2건/);
assert(card.lines.includes('사건 '+id(2)+' · 출처 '+id(1)));
assert.match(card.lines.join(' '),/성공 요청.*실패 요청/);
assert.match(show(page([],[]))[0],/없습니다/);
assert.equal(show(page([{...event,validUntil:5}],[])).length,2);
const other = {...event,sourceSha256:id(8)};
assert.equal(show(page([event,other],[other,event])).length,3);
for (const doc of [page([event,event]),page([], [event]),page([event],[{...event,knownAt:6}]),
  {...page(),relation:'cause'}, {...page(),status:'empty'}]) assert.throws(()=>show(doc));
for (const change of [{validUntil:5},{validFrom:5},{knownAt:7},{sourceSha256:''},{validFrom:4.2}]) {
  const bad = {...event,...change};
  assert.throws(()=>show(page([bad],[bad])));
}
const changed = page();
changed.deployments[0].generationSha256=id(4);
assert.throws(()=>show(changed));
for (const reason of ['sibling_event_gap','late_sibling_event','unmatched_event_binding',
  'conflicting_sibling_event','unverified_sibling_spans','sibling_event_limit',null]) {
  const result=siblingEventDetails(base,{...page(),status:reason?'partial':'restricted',reason});
  assert(typeof result==='string' && !result.includes(id(2)));
}
