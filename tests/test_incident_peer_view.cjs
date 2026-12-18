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
async function read(synthetic,pin) {
  const text = encode({schema:'jjamtong.flow.v1',stage:'pm_ux_incident_owner_view',previous:sha('parent'),
    evidence:{actual:{collectionSha256:sha('c'),joinSha256:sha('j'),storeSha256:sha('s'),
      requests:1,spans:2,status:'matched'},parallel:{pm_core_incident_shared_impact:{access,actual,synthetic}}}});
  return (await readFlow(new Blob([text]),pin || sha(text))).assets;
}
(async () => {
  const readSharing = (value,status='complete') => read({...row,status,references:[{...ref,sharing:value}]});
  const view = await read(row);
  const event = view.incident.events[0];
  assert.match(event.caption,/공유 후보 2건/);
  assert.deepEqual(event.lines.slice(-8),[peer,other].flatMap((c,i) => [
    i ? '후보 2 · 선언' : '후보 1 · 관측','서비스 지문 '+c.serviceSha256,
    '배포 지문 '+c.deploymentSha256,'출처 지문 '+c.sourceSha256]));
  const none = {...sharing,candidates:[]};
  assert.match((await readSharing(none)).incident.events[0].caption,/후보 0건/);
  const limited = {...none,status:'partial',reason:'unknown_inventory'};
  const unknown = (await readSharing(limited,'partial')).incident.events[0];
  assert.match(unknown.caption,/전체 목록 미확인/);
  assert.doesNotMatch(unknown.caption,/0건/);
  assert.match((await read(empty)).incident.caption,/사건 0건/);
  for (const state of [gap,access]) assert.equal((await read(state)).incident,undefined);
  for (const candidates of [[peer,peer],[other,peer],[{...peer,sourceSha256:'raw'}],[{...peer,extra:1}]])
    await assert.rejects(readSharing({...sharing,candidates}));
  await assert.rejects(readSharing(limited));
  await assert.rejects(readSharing({...sharing,propagation:'yes'}));
  await assert.rejects(read({...row,status:'restricted'}));
  await assert.rejects(read(row,sha('wrong')),/Fingerprint/);
})().catch(error => { console.error(error); process.exitCode=1; });
