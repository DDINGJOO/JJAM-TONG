'use strict';
const assert = require('node:assert/strict');
const {downstreamContacts} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = c => c.repeat(64);
const call = {occurredAt:8,callSha256:hash('a'),callSourceSha256:hash('b'),assetSourceSha256:hash('c')};
const pins = {origin:'synthetic',side:'after',knownAt:10,causation:'unknown',operationSha256:hash('4'),
  selectedFailure:{referenceSha256:hash('1'),sourceSha256:hash('2')}};
const page = {...pins,status:'complete',references:[{...call,callSourceSha256:hash('f')},call],count:2};
const row = {validFrom:8,validUntil:9,collectedAt:10,sourceSha256:hash('7')};
const team = {...row,teamSha256:hash('3')};
const owner = {...row,kind:'declared',ownerSha256:hash('5')};
const group = (...references) => ({references,count:references.length,status:references.length ? 'reported' : 'empty'});
const read = patch => downstreamContacts(page,{...pins,selectedCall:call,actualOwnership:'unknown',
  status:'complete',serviceTeams:group(team),assetOwners:group(owner),...patch});
const text = patch => read(patch).lines.join(' ');
assert.match(read().title,/하위 호출 2/);
for (const c of 'ab357') assert.ok(text().includes(hash(c)));
assert.match(text(),/유효 기간 8 이상 9 미만 · 수집 시각 10/);
assert.match(text({serviceTeams:group()}),/서비스 담당 팀 · 확인된 0건.*신고 소유자/);
assert.doesNotMatch(text({serviceTeams:group()}),/담당 팀 지문/);
assert.match(text({serviceTeams:group(),assetOwners:group(),status:'empty'}),/주장 · 확인된 0건/);
for (const [reason,label] of [['late_contact',/이후/],['contact_gap',/누락/],['contact_limit',/한도/]])
  assert.match(text({status:'partial',serviceTeams:{status:'partial',reason}}),label);
assert.match(text({status:'conflict',assetOwners:{...group(owner,{...owner,ownerSha256:hash('6')}),status:'conflict'}}),/상충/);
for (const patch of [{status:'restricted'},{side:'before'},{knownAt:11},{selectedFailure:{...pins.selectedFailure,sourceSha256:hash('8')}},
  {selectedCall:{...call,assetSourceSha256:hash('e')}},{selectedCall:{...call,callSourceSha256:hash('8')}},
  {serviceTeams:group(team,team)},{assetOwners:group({...owner,kind:'other'})},{assetOwners:{...group(owner),count:2}},
  {serviceTeams:{status:'partial',reason:'contact_scope_mismatch'},status:'partial'}])
  assert.throws(()=>read(patch));
for (const patch of [{validUntil:8},{validFrom:9},{sourceSha256:'invalid'},{collectedAt:11},{extra:true}])
  assert.throws(()=>read({serviceTeams:group({...team,...patch})}));
// No call can be selected in either case. Preserve the parent notice or zero count.
for (const parent of [{...page,status:'empty',references:[],count:0},
  {origin:'synthetic',status:'partial',reason:'downstream_gap'}])
  assert.equal(downstreamContacts(parent,undefined),null);
