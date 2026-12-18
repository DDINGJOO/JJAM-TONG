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
async function read(synthetic,page=result,pin) {
  const group = synthetic => ({actual,access,synthetic});
  const text = encode({schema:'jjamtong.flow.v1',stage:'pm_ux_peer_requests_view',previous:sha('parent'),
    evidence:{actual:{collectionSha256:sha('c'),joinSha256:sha('j'),storeSha256:sha('s'),
      requests:1,spans:2,status:'matched'},peers:group(row),workload:group(run),events:group(events),
      owners:group(owner),requests:{...group(page),gap,empty:{...result,count:0,references:[]}},
      parallel:{pm_core_peer_request_assets:{...group(synthetic),gap,
        empty:{...assets,count:0,references:[]}}}}});
  return (await readFlow(new Blob([text]),pin || sha(text))).assets;
}
(async () => {
  const comparison = async a => (await read(a)).incident.events[0].workload.comparison;
  const view = await comparison(assets);
  assert.match(view.owners.caption,/담당 기록 1건/);
  assert.equal(view.requests[0].lines.length,3);
  assert.match(view.requests[1].caption,/요청 2 .*다른 자산 근거 2건/);
  assert.match(view.requests[1].lines[3],/실제 사용 여부는 미확인/);
  assert.deepEqual(view.requests[1].lines.slice(4),['선언','관측'].flatMap(kind =>
    [kind+' · 자산 지문 '+declared.assetSha256,'자산 출처 지문 '+declared.sourceSha256]));
  assert.match((await comparison({...assets,count:0,references:[]})).requests[1].caption,/근거 0건/);
  assert.match((await comparison(gap)).lines.at(-1),/수집 공백/);
  assert.equal((await read(access)).incident,undefined);
  assert.equal((await read(assets,access)).incident,undefined);
  for (const change of [{incident},{candidate:other},{buildSha256:sha('wrong')},{knownAt:7},
    {count:1},{usage:'confirmed'},{request:{...request,sourceSha256:sha('other')}},
    {references:[observed,declared]},{references:[declared,declared]},
    {references:[selection,observed]},{sharedAssetSha256:declared.assetSha256}])
    await assert.rejects(read({...assets,...change}));
  await assert.rejects(read(assets,{...result,references:[request,request]}));
  await assert.rejects(read(assets,result,sha('wrong')),/Fingerprint/);
})().catch(error => { console.error(error); process.exitCode=1; });
