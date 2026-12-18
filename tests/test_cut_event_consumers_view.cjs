'use strict';
const assert = require('node:assert/strict');
const {siblingEventDetails} = require('../jjamtong/tools/evidence_web/static/unified.js');
const id = n => String(n).repeat(64);
const event = {sourceSha256:id(1),referenceSha256:id(2),validFrom:3,validUntil:6,knownAt:4};
const span = {startUnixNano:'4000000000',endUnixNano:'5000000000'};
const row = {side:'before',deploymentSha256:id(3),assetSha256:id(4),generationSha256:id(5)};
const base = {origin:'synthetic',status:'complete',knownAt:5,serviceSha256:id(9)};
const page = call => ({...base,deployments:[{...row,references:[{spans:[call]}]}]});
const mapping = {validFrom:4,validUntil:6,linkKnownAt:5,assetKnownAt:4,linkSourceSha256:id(7),assetSourceSha256:id(8)};
const request = {sourceSha256:id(4),referenceSha256:id(5),operationSha256:id(6),outcome:'failure',occurredAt:4,collectedAt:5};
const service = {serviceSha256:id(1),deploymentSha256:id(2),buildIdentitySha256:id(3),workloadSha256:id(4),
  mappings:[mapping],requests:[request],failureObserved:true};
const view = {origin:'synthetic',status:'complete',propagation:'unknown',knownAt:5,selectedEvent:event,
  assetSha256:id(4),generationSha256:id(5),consumers:[service]};
const show = patch => siblingEventDetails(page(span),{...page({...span,events:[event]}),relation:'time_overlap'},
  {...view,...patch}).get('before:'+id(3));
const services = show({consumers:[service,{...service,serviceSha256:id(2),failureObserved:false,requests:[]},
  {...service,serviceSha256:id(3),failureObserved:false,requests:[{...request,sourceSha256:id(8),outcome:'success'}]}]})[1].services;
assert.deepEqual(services.map(s=>s.title),['서비스 1 · 실패 요청 관측','서비스 2 · 요청 미관측','서비스 3 · 성공 요청만 관측']);
assert.ok(services[0].lines.at(-1).includes(request.sourceSha256));
assert.equal(show({status:'empty',consumers:[]})[1].services.length,0);
for (const patch of [{knownAt:6},{generationSha256:id(6)},{assetSha256:id(7)},{consumers:[]},
  {selectedEvent:{...event,sourceSha256:id(2)}},{selectedEvent:{...event,validUntil:7}},{consumers:[service,service]}])
  assert.throws(()=>show(patch));
for (const patch of [{failureObserved:false},{serviceSha256:id(9)},{mappings:[{...mapping,validFrom:5}]},
  {requests:[{...request,collectedAt:6}]},{requests:[request,request]},{mappings:[{...mapping,validUntil:7}]}])
  assert.throws(()=>show({consumers:[{...service,...patch}]}));
for (const reason of ['late_consumer_request','late_consumer_mapping','consumer_history_gap',
  'conflicting_consumer_history','unverified_span_event',null]) {
  const cards = show({status:reason?'partial':'restricted',reason});
  assert.equal(cards.length,3);
  assert.equal(cards[2].services,undefined);
}
