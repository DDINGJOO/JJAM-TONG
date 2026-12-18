'use strict';
const assert = require('node:assert/strict');
const {siblingSpanDetails,siblingRequestDetails} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const candidate = {deploymentSha256:id(1),workloadSha256:id(2),generationSha256:id(3),assetSha256:id(4)};
const call = {occurredAt:6,buildIdentitySha256:id(5)};
const peers = {sides:{before:{observedCall:call,candidates:[candidate]}}};
const cut = {selectedPeerFailure:{operationSha256:id(6)},knownAt:7,serviceSha256:id(7)};
const ref = {sourceSha256:id(8),referenceSha256:id(9),period:'after',occurredAt:7,collectedAt:7,outcome:'failure'};
const row = {...candidate,side:'before',failureAt:6,buildIdentitySha256:id(5),startInclusive:6,endExclusive:8,references:[ref]};
const requests = {origin:'synthetic',status:'complete',execution:'unknown',causation:'unknown',
  knownAt:7,serviceSha256:id(7),operationSha256:id(6),deployments:[row]};
const span = {sourceSha256:id(1),referenceSha256:id(2),operationSha256:id(3),startUnixNano:'7000000000',
  endUnixNano:'7000000000',collectedAt:7,error:false};
const page = (spans=[span],changes={}) => ({...requests,status:spans.length?'complete':'empty',
  deployments:[{...row,references:[{...ref,spanStatus:spans.length?'complete':'empty',spans,...changes}]}]});
const show = group => siblingRequestDetails(cut,peers,requests,group).get('before:'+id(1));
const card = show(page())[1];
assert.match(card.title,/실패 요청 · 호출 1건 · 오류 기록 0건/);
assert(card.lines.join(' ').includes('호출 '+id(2)+' · 출처 '+id(1)));
assert.match(show(page([]))[1].title,/호출 0건/);
for (const change of [{error:1},{startUnixNano:'6999999999'},{endUnixNano:'7000000001'},
  {endUnixNano:7000000000},{collectedAt:8},{operationSha256:'x'}])
  assert.throws(()=>show(page([{...span,...change}])));
assert.throws(()=>show(page([span,span])));
for (const change of [{sourceSha256:id(3)},{spanStatus:'empty'},{outcome:'success'}])
  assert.throws(()=>show(page([span],change)));
for (const reason of ['sibling_span_gap','late_sibling_span','unmatched_span_binding',
  'conflicting_sibling_span','unverified_sibling_requests',null]) {
  const lines=show({...page(),status:reason?'partial':'restricted',reason});
  assert(lines.every(line=>typeof line==='string' && !line.includes('호출 '+id(2))));
}
assert.throws(()=>siblingSpanDetails(requests,{...page(),knownAt:8}));
assert(!JSON.stringify(siblingRequestDetails(cut,peers,{...requests,status:'restricted'},page())
  .get('before:'+id(1))).includes(id(9)));
