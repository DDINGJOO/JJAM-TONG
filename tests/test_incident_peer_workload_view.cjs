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
const peer = {serviceSha256:'a'.repeat(64),deploymentSha256:sha('dep'),sourceSha256:sha('src'),kind:'observed'};
const other = {...peer,serviceSha256:'b'.repeat(64),kind:'declared'};
const sharing = {status:'complete',propagation:'unknown',candidates:[peer,other]};
const ref = {sourceSha256:sha('one'),referenceSha256:sha('same'),occurredAt:5,validity:match,sharing};
const row = {...empty,references:[ref],count:1};
const incident = {sourceSha256:ref.sourceSha256,referenceSha256:ref.referenceSha256,occurredAt:5};
const link = {kind:'observed',buildSha256:sha('build'),sourceSha256:sha('link'),
  workloadSha256:sha('resource'),collectedAt:7};
const run = {origin:'synthetic',incident,selection,candidate:other,collectionStatus:'partial',
  sharingStatus:'complete',knownAt:8,propagation:'unknown',status:'match',reason:null,evidence:[link]};
async function read(synthetic,pin) {
  const text = encode({schema:'jjamtong.flow.v1',stage:'pm_ux_incident_peer_view',previous:sha('parent'),
    evidence:{actual:{collectionSha256:sha('c'),joinSha256:sha('j'),storeSha256:sha('s'),
      requests:1,spans:2,status:'matched'},peers:{actual,access,synthetic:row},
      parallel:{pm_core_incident_peer_workload:{access,actual,synthetic}}}});
  return (await readFlow(new Blob([text]),pin || sha(text))).assets;
}
(async () => {
  const detail = async changes => (await read({...run,...changes})).incident.events[0].workload;
  const view = await detail({});
  assert.match(view.caption,/후보 2 · 실행 관측/);
  assert.match(view.lines[0],/인지 시각 8초/);
  assert.deepEqual(view.lines.slice(-3),['빌드 지문 '+link.buildSha256,
    '워크로드 지문 '+link.workloadSha256,'출처 지문 '+link.sourceSha256]);
  assert.match((await detail({status:'unknown',reason:'no_link',evidence:[]})).caption,/근거 없음/);
  assert.match((await detail({status:'unknown',reason:'declaration_only',
    evidence:[{...link,kind:'declared'}]})).caption,/선언만/);
  assert.match((await detail({status:'conflict',reason:'multiple_builds',
    evidence:[link,{...link,buildSha256:sha('second')}]})).caption,/충돌/);
  assert.match((await detail({status:'partial',reason:'incomplete_link'})).caption,/부분 수집/);
  for (const state of [gap,access]) assert.equal((await read(state)).incident,undefined);
  for (const change of [{candidate:{...peer,sourceSha256:sha('bad')}},{selection:{...selection,assetSha256:sha('bad')}},
    {incident:{...incident,occurredAt:6}},{knownAt:6},{evidence:[]},{status:'restricted'},
    {evidence:[{...link,sourceSha256:'raw'}]}]) await assert.rejects(detail(change));
  await assert.rejects(read(run,sha('bad')),/Fingerprint/);
})().catch(error => { console.error(error); process.exitCode=1; });
