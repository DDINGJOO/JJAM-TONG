'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFlow} = require('../jjamtong/tools/evidence_web/static/unified.js');
const sha = v => createHash('sha256').update(v).digest('hex');
const encode = v => JSON.stringify(v,(_,x) => x && typeof x === 'object' && !Array.isArray(x)
  ? Object.fromEntries(Object.keys(x).sort().map(k => [k,x[k]])) : x);
const actual = {origin:'recorded',status:'unknown',reason:'missing_scope'};
const access = {origin:'synthetic',status:'restricted'};
const gap = {origin:'synthetic',status:'partial',reason:'gap'};
const selection = {assetSha256:sha('disk'),sourceSha256:sha('origin'),kind:'declared',
  buildSha256:sha('b'),traceSha256:sha('t'),deploymentSha256:sha('d')};
const empty = {origin:'synthetic',status:'complete',collectionStatus:'partial',match:'temporal_only',
  selection,count:0,references:[]};
const match = {status:'match'};
const missing = {status:'unknown',reason:'unverified_source'};
const ref = {sourceSha256:sha('one'),referenceSha256:sha('same'),occurredAt:5,
  validity:match,previousValidity:match,change:'unchanged'};
const refs = [ref,{...ref,sourceSha256:sha('two'),previousValidity:null,change:'newly_known'},
  {...ref,sourceSha256:sha('three'),previousValidity:missing,change:'changed'}];
const row = {...empty,status:'partial',previousKnownAt:6,knownAt:8,references:refs,count:3};
async function read(synthetic,pin) {
  const text = encode({schema:'jjamtong.flow.v1',stage:'pm_ux_incident_validity_view',previous:sha('parent'),
    evidence:{actual:{collectionSha256:sha('c'),joinSha256:sha('j'),storeSha256:sha('s'),
      requests:1,spans:2,status:'matched'},parallel:{pm_core_incident_knowledge_delta:{access,actual,synthetic}}}});
  return (await readFlow(new Blob([text]),pin || sha(text))).assets;
}
(async () => {
  const view = await read(row);
  assert.equal(view.partial,true);
  const events = view.incident.events;
  assert.deepEqual(events.map(e=>e.lines[1].split(' ').at(-1)),refs.map(r=>r.sourceSha256));
  assert.match(events[0].caption,/5초.*판정 유지/);
  assert.match(events[1].caption,/새로 확인/);
  assert.match(events[2].caption,/판정 변경/);
  assert.match(events[2].lines[2],/최초 조사.*6초.*출처/);
  assert.match(events[2].lines[3],/재조사.*8초.*확인했습니다/);
  assert.match((await read({...row,...empty})).incident.caption,/0건/);
  for (const state of [gap,access,{...gap,status:'unknown',reason:'incomparable_history'}])
    assert.equal((await read(state)).incident,undefined);
  for (const invalid of [{previousKnownAt:8},{knownAt:5},{count:1},{status:'complete'},
      {status:'restricted'},{references:[ref,ref,refs[2]]}])
    await assert.rejects(read({...row,...invalid}));
  for (const invalid of [{change:'changed'},{previousValidity:null},{occurredAt:7},
      {previousValidity:{...match,body:'hidden'}},{sourceSha256:'bad'}])
    await assert.rejects(read({...row,references:[{...ref,...invalid},...refs.slice(1)]}));
  await assert.rejects(read(row,sha('wrong')),/mismatch/);
})().catch(e=>{console.error(e); process.exitCode=1;});
