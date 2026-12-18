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
const run = {origin:'synthetic',incident,selection,candidate:peer,collectionStatus:'partial',
  sharingStatus:'complete',knownAt:8,propagation:'unknown',status:'match',reason:null,evidence:[link]};
const first = {...incident,sourceSha256:sha('elsewhere')};
const second = {...first,referenceSha256:sha('second')};
const events = {origin:'synthetic',workload:run,status:'complete',propagation:'unknown',
  match:'temporal_only',references:[first,second],count:2};
async function read(synthetic,pin) {
  const text = encode({schema:'jjamtong.flow.v1',stage:'pm_ux_peer_workload_view',previous:sha('parent'),
    evidence:{actual:{collectionSha256:sha('c'),joinSha256:sha('j'),storeSha256:sha('s'),
      requests:1,spans:2,status:'matched'},peers:{actual,access,synthetic:row},
      workload:{actual,access,synthetic:run},parallel:{pm_core_peer_events:{access,actual,synthetic}}}});
  return (await readFlow(new Blob([text]),pin || sha(text))).assets;
}
(async () => {
  const compare = async changes => (await read({...events,...changes})).incident.events[0].workload.comparison;
  const view = await compare({});
  assert.match(view.caption,/2건 확인/);
  assert.match(view.lines[0],/인지 시각 8초/);
  assert.deepEqual(view.lines.slice(1),[first,second].flatMap((ref,i) =>
    ['상대 사건 '+(i+1)+' · 발생 시각 5초','출처 지문 '+ref.sourceSha256,'참조 지문 '+ref.referenceSha256]));
  assert.match((await compare({count:0,references:[]})).caption,/0건 확인/);
  assert.match((await compare({count:0,references:[],status:'partial'})).caption,/부분 수집/);
  for (const state of [gap,access]) assert.equal((await read(state)).incident,undefined);
  for (const changes of [{count:1},{references:[first,first]},{references:[incident,second]},
    {references:[first,{...second,occurredAt:6}]},{propagation:'confirmed'},
    {workload:{...run,evidence:[{...link,buildSha256:sha('other')}]}}])
    await assert.rejects(compare(changes));
  await assert.rejects(read(events,sha('wrong')),/Fingerprint/);
})().catch(error => { console.error(error); process.exitCode=1; });
