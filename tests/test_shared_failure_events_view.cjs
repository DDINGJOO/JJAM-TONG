'use strict';
const assert = require('node:assert/strict');
const {sharedFailureEvents} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const request = {outcome:'failure',occurredAt:6,sourceSha256:hash('a'),referenceSha256:hash('b')};
const pins = {origin:'synthetic',knownAt:8,generationSha256:hash('c'),selectedPeer:{deploymentSha256:hash('d')}};
const peer = {...pins,status:'complete',count:2,success:1,failure:1,duplicates:0,
  references:[{...request,outcome:'success',sourceSha256:hash('e')},request]};
const event = {sourceSha256:hash('1'),referenceSha256:hash('2'),validFrom:6,validUntil:7,knownAt:8};
const read = patch => sharedFailureEvents(peer,{...pins,selectedPeerFailure:request,status:'complete',
  count:1,references:[event],...patch});
assert.equal(read().index,1);
assert.equal(read().fromEnd,1);
const reversed = {...peer,references:[request,peer.references[0]]};
const first = sharedFailureEvents(reversed,{...pins,selectedPeerFailure:request,status:'complete',
  count:1,references:[event]});
assert.equal(first.fromEnd,2);
assert.match(first.title,/실패 요청 1/);
assert.match(read().title,/실패 요청 2/);
assert.match(read().lines[0],/인과관계는 미확인/);
assert.match(read().lines[1],/6 이상 7 미만/);
assert.ok(read().lines[1].includes(event.sourceSha256));
assert.match(read({status:'empty',count:0,references:[]}).lines[0],/확인된 0건/);
for (const [reason,pattern] of [['shared_event_gap',/수집되지/],['late_shared_event',/이후/],
  ['conflicting_shared_event',/상충/]]) {
  const view = sharedFailureEvents(peer,{origin:'synthetic',reason,status:reason.startsWith('conflict')?'conflict':'partial'});
  assert.match(view.notice,pattern);
  assert.equal(view.lines,undefined);
}
for (const patch of [{selectedPeerFailure:peer.references[0]},{selectedPeerFailure:{...request,sourceSha256:hash('e')}},
  {generationSha256:hash('6')},{selectedPeer:{}},{knownAt:9},{count:2},{count:2,references:[event,event]},
  {status:'restricted'},{origin:'actual'}]) assert.throws(()=>read(patch));
for (const patch of [{validUntil:6},{validFrom:7},{knownAt:9},{knownAt:5},{sourceSha256:'bad'},{body:true}])
  assert.throws(()=>read({references:[{...event,...patch}]}));
