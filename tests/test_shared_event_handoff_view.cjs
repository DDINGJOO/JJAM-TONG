'use strict';
const assert = require('node:assert/strict');
const {sharedEventHandoff} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const event = {referenceSha256:hash('1'),sourceSha256:hash('2')};
const pins = {origin:'synthetic',knownAt:19,generationSha256:hash('3'),
  selectedPeerFailure:{occurredAt:7,referenceSha256:hash('4')}};
const page = {...pins,status:'complete',count:2,references:[{...event,sourceSha256:hash('5')},event]};
const ref = {validFrom:7,validUntil:19,collectedAt:10,sourceSha256:hash('6')};
const before = {at:7,status:'reported',references:[ref],teamSha256:hash('a')};
const now = {at:19,status:'reported',references:[{...ref,validFrom:19,validUntil:22}],teamSha256:hash('b')};
const view = patch => sharedEventHandoff(page,{...pins,selectedEvent:event,atFailure:before,
  atInvestigation:now,changed:true,status:'complete',...patch});
assert.match(view().title,/변경$/);
for (const value of [event.sourceSha256,before.teamSha256,now.teamSha256,ref.sourceSha256,'서비스 담당 팀'])
  assert.ok(view().lines.join(' ').includes(value));
assert.match(view({changed:false,atInvestigation:{...now,teamSha256:before.teamSha256}}).title,/동일/);
for (const [status,reason,text] of [['partial','late_asset_team','수집 지연'],
  ['partial','missing_asset_team','이력 누락'],['conflict','conflicting_asset_team','이력 상충']]) {
  const result = view({status,changed:null,atFailure:{at:7,status,reason}});
  assert.match(result.title,/미확인/);
  assert.ok(result.lines.join('').includes(text));
}
assert.ok(sharedEventHandoff(page,{origin:'synthetic',status:'partial',reason:'asset_team_gap'}).notice);
for (const patch of [{status:'restricted'},{changed:false},{selectedEvent:{...event,sourceSha256:hash('9')}},
  {selectedPeerFailure:{...pins.selectedPeerFailure,referenceSha256:hash('8')}},{generationSha256:hash('9')},
  {atFailure:{...before,at:8}},{atInvestigation:{...now,teamSha256:'bad'}}]) assert.throws(()=>view(patch));
for (const patch of [{validUntil:7},{validFrom:8},{collectedAt:20},{sourceSha256:'bad'},{extra:1}])
  assert.throws(()=>view({atFailure:{...before,references:[{...ref,...patch}]}}));
