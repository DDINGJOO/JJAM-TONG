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
const request = {occurredAt:5,collectedAt:6,referenceSha256:sha('r'),sourceSha256:sha('proxy'),
  workloadSha256:link.workloadSha256};
const another = {...request,referenceSha256:sha('r2'),collectedAt:8};
const result = {...owner,match:'temporal_only',status:'complete',count:2,references:[another,request]};
delete result.claims;
delete result.assetSha256;
const declared = {assetSha256:sha('queue'),sourceSha256:sha('catalog'),kind:'declared'};
const observed = {...declared,kind:'observed'};
const assets = {origin:'synthetic',status:'complete',usage:'unknown',candidate:peer,
  buildSha256:link.buildSha256,incident:second,knownAt:8,sharedAssetSha256:selection.assetSha256,
  request,count:2,references:[declared,observed]};
const neighbor = {...other,deploymentSha256:sha('third')};
const source = {...neighbor,kind:'observed'};
const selected = {origin:'synthetic',status:'complete',usage:'unknown',propagation:'unknown',
  candidate:peer,incident:second,knownAt:8,buildSha256:link.buildSha256,request,asset:observed,
  count:2,candidates:[neighbor,source]};
async function read(value,base=assets,pin,metadata) {
  const group = synthetic => ({actual,access,synthetic});
  let text = encode({schema:'jjamtong.flow.v1',stage:'pm_ux_peer_request_assets_view',previous:sha('parent'),
    evidence:{actual:{collectionSha256:sha('c'),joinSha256:sha('j'),storeSha256:sha('s'),
      requests:1,spans:2,status:'matched'},peers:group(row),workload:group(run),events:group(events),
      owners:group(owner),requests:{...group(result),gap,empty:{...result,count:0,references:[]}},
      assets:{...group(base),gap,empty:{...assets,count:0,references:[]}},
      parallel:{pm_core_peer_asset_neighbors:{...group(value),gap,empty:{...selected,count:0,candidates:[]}}}}});
  if (metadata) text = text.replace('"assets":','"annotations":'+metadata+',"assets":');
  return (await readFlow(new Blob([text]),pin || sha(text))).assets;
}
(async () => {
  const withKeys = keys => read(selected,assets,undefined,keys);
  assert.deepEqual(await withKeys('[{"10":true,"2":false}]'),await read(selected));
  await assert.rejects(withKeys('[{"10":true,"10":false}]'),/Invalid flow/);
  await assert.rejects(withKeys('[{"10":true,"3":false,"2":false}]'),/Invalid flow/);
  const entries = async value => (await read(value)).incident.events[0].workload.comparison.requests;
  const [unselected,entry] = await entries(selected);
  assert.equal(unselected.neighbors,undefined);
  assert.match(entry.neighbors.caption,/자산 근거 2 · 공유 배포 1건/);
  assert.deepEqual(entry.neighbors.groups[0].lines,['서비스 지문 '+neighbor.serviceSha256,
    '배포 지문 '+neighbor.deploymentSha256,'선언 · 출처 지문 '+neighbor.sourceSha256,
    '관측 · 출처 지문 '+source.sourceSha256]);
  assert.match((await entries({...selected,count:0,candidates:[]}))[1].neighbors.caption,/0건/);
  assert.match((await entries(gap))[1].lines.at(-1),/수집 공백/);
  assert.equal((await read(access)).incident,undefined);
  assert.equal((await read(selected,access)).incident,undefined);
  for (const change of [{incident},{request:another},{asset:{...observed,sourceSha256:sha('x')}},
    {buildSha256:sha('x')},{usage:'confirmed'},{propagation:'confirmed'},{count:0},
    {candidates:[source,neighbor]},{candidates:[neighbor,neighbor]},{candidates:[peer,source]}])
    await assert.rejects(read({...selected,...change}));
  await assert.rejects(read(selected,assets,sha('wrong')),/Fingerprint/);
})().catch(error => { console.error(error); process.exitCode=1; });
