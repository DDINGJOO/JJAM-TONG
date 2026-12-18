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
const claim = {kind:'observed',ownerSha256:'a'.repeat(64),sourceSha256:sha('inventory')};
const alt = {...claim,kind:'declared',ownerSha256:'b'.repeat(64)};
const ref = {sourceSha256:sha('one'),referenceSha256:sha('same'),occurredAt:5,
  validity:match,ownership:{status:'reported',claims:[claim]}};
const row = {...empty,knownAt:1700000000,references:[ref],count:1};
async function read(synthetic,pin) {
  const text = encode({schema:'jjamtong.flow.v1',stage:'pm_ux_incident_delta_view',previous:sha('parent'),
    evidence:{actual:{collectionSha256:sha('c'),joinSha256:sha('j'),storeSha256:sha('s'),
      requests:1,spans:2,status:'matched'},parallel:{pm_core_incident_asset_owners:{access,actual,synthetic}}}});
  return (await readFlow(new Blob([text]),pin || sha(text))).assets;
}
(async () => {
  const view = await read(row);
  assert.equal(view.partial,true);
  assert.match(view.incident.lines.join(' '),/인계를 보류/);
  assert.match(view.incident.events[0].lines.join(' '),/관측 · 담당/);
  const second = {...ref,sourceSha256:sha('two'),ownership:{status:'conflict',claims:[claim,alt]}};
  const conflict = {...row,status:'partial',count:2,references:[ref,second]};
  const events = (await read(conflict)).incident.events;
  assert.match(events[1].caption,/충돌/);
  assert.deepEqual(events[1].lines.slice(-2),['선언 · 담당 지문 '+alt.ownerSha256,'담당 출처 지문 '+alt.sourceSha256]);
  const lost = {...ref,validity:missing,ownership:{status:'unknown',reason:'unverified_link'}};
  assert.match((await read({...row,status:'partial',references:[lost]})).incident.events[0].caption,/미확인/);
  assert.match((await read({...row,...empty})).incident.caption,/0건/);
  for (const state of [gap,access]) assert.equal((await read(state)).incident,undefined);
  for (const invalid of [{knownAt:4},{status:'restricted'},{references:[lost]},{references:[second]},
      {references:[{...ref,validity:missing}],status:'partial'}])
    await assert.rejects(read({...row,...invalid}));
  for (const claims of [[],[claim,claim],[alt,claim],[{...claim,sourceSha256:'raw'}],[{...claim,extra:1}]])
    await assert.rejects(read({...row,references:[{...ref,ownership:{status:'reported',claims}}]}));
  await assert.rejects(read(row,sha('wrong')),/Fingerprint/);
})().catch(error => { console.error(error); process.exitCode=1; });
