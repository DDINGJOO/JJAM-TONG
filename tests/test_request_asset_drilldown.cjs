'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFlow} = require('../jjamtong/tools/evidence_web/static/unified.js');
const sha = v => createHash('sha256').update(v).digest('hex');
const json = v => JSON.stringify(v,(_,x) => x && typeof x === 'object' && !Array.isArray(x)
  ? Object.fromEntries(Object.keys(x).sort().map(k => [k,x[k]])) : x);
const actual = {collectionSha256:sha('collect'),joinSha256:sha('join'),storeSha256:sha('store'),
  requests:2,spans:4,status:'matched'};
const restricted = {origin:'synthetic',status:'restricted'};
const ref = {assetSha256:sha('disk'),sourceSha256:'1'.repeat(64),kind:'declared'};
const sample = {origin:'synthetic',status:'complete',collectionStatus:'partial',buildSha256:sha('build'),
  deploymentSha256:sha('release'),traceSha256:sha('request'),references:[ref,{...ref,sourceSha256:'2'.repeat(64)}]};
const make = synthetic => json({schema:'jjamtong.flow.v1',stage:'pm_ux_first_evidence',previous:sha('prior'),
  evidence:{actual,browser:['가'],parallel:{pm_core_asset_references:{access:restricted,synthetic,
    actual:{origin:'recorded',status:'unknown',reason:'missing_scope'}}}}});
const read = (text,pin=sha(text)) => readFlow(new Blob([text]),pin);
(async () => {
  const raw = make(sample);
  const {assets} = await read(raw.replace('가','\\uac00'));
  assert.equal(assets.partial,true);
  assert.equal(assets.recorded.requests,2);
  assert(!json(assets.recorded).includes(sample.traceSha256));
  assert.deepEqual(assets.lines.map(line => line.split(' ').at(-1)),[sample.traceSha256,sample.buildSha256,
    sample.deploymentSha256,ref.assetSha256,ref.sourceSha256,ref.assetSha256,'2'.repeat(64)]);
  assert.match((await read(make({...sample,references:[]}))).assets.lines.at(-1),/없습니다/);
  assert.match((await read(make(restricted))).assets.lines[0],/권한/);
  for (const bad of [{...sample,origin:'recorded'},{...sample,status:'restricted'},
    {...sample,references:[ref,ref]},{...sample,references:[...sample.references].reverse()},
    {...sample,references:[{...ref,kind:'other'}]},{...sample,traceSha256:'bad'}])
    await assert.rejects(read(make(bad)));
  await assert.rejects(read(raw.replace('"requests":2','"requests":2,"requests":2')));
  await assert.rejects(read(raw,sha('wrong')),/mismatch/);
})().catch(e => { console.error(e); process.exitCode = 1; });
