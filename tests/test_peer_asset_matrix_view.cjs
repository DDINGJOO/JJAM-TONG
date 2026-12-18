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
const source = {...neighbor,serviceSha256:'c'.repeat(64),kind:'observed'};
const selected = {origin:'synthetic',status:'complete',usage:'unknown',propagation:'unknown',
  candidate:peer,incident:second,knownAt:8,buildSha256:link.buildSha256,request,asset:observed,
  count:2,candidates:[neighbor,source]};
const {candidates,...pins} = selected;
function deployment({deploymentSha256,serviceSha256,kind,sourceSha256}) {
  return {deploymentSha256,serviceSha256,observed:kind==='observed',
    intervals:[{kind,sourceSha256,validFrom:5,validUntil:6}]};
}
const rows = [deployment(source),deployment(neighbor)];
const matrix = {...pins,rows};
async function read(value,neighbors=selected,pin) {
  const base = assets;
  const group = synthetic => ({actual,access,synthetic});
  let text = encode({schema:'jjamtong.flow.v1',stage:'pm_ux_open_recovery',previous:sha('parent'),
    evidence:{actual:{collectionSha256:sha('c'),joinSha256:sha('j'),storeSha256:sha('s'),
      requests:1,spans:2,status:'matched'},peers:group(row),workload:group(run),events:group(events),
      owners:group(owner),requests:{...group(result),gap,empty:{...result,count:0,references:[]}},
      assets:{...group(base),gap,empty:{...assets,count:0,references:[]}},
      neighbors:{...group(neighbors),gap,empty:{...selected,count:0,candidates:[]}},
      parallel:{pm_core_peer_asset_source_matrix:{...group(value),gap}}}});
  return (await readFlow(new Blob([text]),pin || sha(text))).assets;
}
(async () => {
  const entry = async (...args) => (await read(...args)).incident.events[0].workload.comparison.requests[1];
  const view = (await entry(matrix)).neighbors;
  assert.match(view.groups[0].caption,/관측 근거 있음/);
  assert.match(view.groups[1].caption,/선언만 있음/);
  assert.equal(view.groups[0].lines.at(-1),'겹치는 구간 5 이상 6 미만');
  assert.match((await entry({...matrix,count:0,rows:[]},{...selected,count:0,candidates:[]})).neighbors.caption,/0건/);
  assert.match((await entry(gap)).lines.at(-1),/수집 공백/);
  assert.match((await entry({...gap,reason:'matrix_limit'})).lines.at(-1),/50건/);
  assert.equal((await read(access)).incident,undefined);
  await assert.rejects(read(matrix,selected,sha('wrong')),/Fingerprint/);
  for (const change of [{rows:[...rows].reverse()},{count:1,rows:[rows[0]]},{asset:declared},
    {buildSha256:sha('different')},{request:another},{propagation:'confirmed'}])
    await assert.rejects(read({...matrix,...change}));
  for (const change of [{validUntil:5},{validFrom:6},{sourceSha256:sha('wrong')},{kind:'declared'}])
    await assert.rejects(read({...matrix,rows:[{...rows[0],intervals:[{...rows[0].intervals[0],...change}]},rows[1]]}));
})().catch(error => { console.error(error); process.exitCode=1; });
