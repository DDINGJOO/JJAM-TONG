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
const claim = {ownerSha256:sha('owner'),sourceSha256:sha('inventory'),kind:'declared'};
const owner = {origin:'synthetic',incident:second,knownAt:8,candidate:peer,assetSha256:selection.assetSha256,
  buildSha256:link.buildSha256,propagation:'unknown',status:'reported',claims:[claim]};
async function read(synthetic,pin,page=events) {
  const group = synthetic => ({actual,access,synthetic});
  const text = encode({schema:'jjamtong.flow.v1',stage:'pm_ux_peer_events_view',previous:sha('parent'),
    evidence:{actual:{collectionSha256:sha('c'),joinSha256:sha('j'),storeSha256:sha('s'),
      requests:1,spans:2,status:'matched'},peers:group(row),workload:group(run),events:group(page),
      parallel:{pm_core_peer_owners:group(synthetic)}}});
  return (await readFlow(new Blob([text]),pin || sha(text))).assets;
}
(async () => {
  const comparison = async row => (await read(row)).incident.events[0].workload.comparison;
  const view = (await comparison(owner)).owners;
  assert.match(view.caption,/상대 사건 2.*담당 기록 1건/);
  assert.match(view.lines[0],/서비스 담당자는 미확인/);
  assert.deepEqual(view.lines.slice(1),['선언 · 담당 지문 '+claim.ownerSha256,'담당 출처 지문 '+claim.sourceSha256]);
  assert.match((await comparison({...owner,claims:[]})).owners.caption,/0건/);
  assert.match((await comparison({...owner,status:'conflict'})).owners.caption,/상충/);
  const {claims,...base} = owner;
  assert.match((await comparison({...base,status:'partial',reason:'claim_limit'})).owners.caption,/부분 수집/);
  assert.match((await comparison({origin:'synthetic',status:'conflict',reason:'unverified_assets'})).lines.at(-1),/상충/);
  for (const state of [gap,access]) assert.equal((await read(state)).incident,undefined);
  for (const changes of [{incident},{knownAt:9},{candidate:other},{assetSha256:sha('x')},
    {buildSha256:selection.buildSha256},{claims:[claim,claim]},{claims:[{...claim,sourceSha256:'bad'}]},
    {claims:[claim,{...claim,ownerSha256:'f'.repeat(64)}]}])
    await assert.rejects(comparison({...owner,...changes}));
  await assert.rejects(read(owner,null,{...events,status:'partial'}));
  await assert.rejects(read(owner,sha('wrong')),/Fingerprint/);
})().catch(error => { console.error(error); process.exitCode=1; });
