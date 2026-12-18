'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFlow} = require('../jjamtong/tools/evidence_web/static/unified.js');

const scope = {organization:'studio',environment:'south',service:'mailer'};
const execution = {resource:['edge','node','42'],deployment:'green',build:'v3'};
const request = {...scope,...execution,reference:'Q8',source:'sample',validAt:7,knownAt:8};
const link = {source:'registry',kind:'declared',assetOwner:'ops',validFrom:6,validUntil:9,collectedAt:8};
const impact = {organization:scope.organization,environment:scope.environment,resource:execution.resource,
  validAt:7,knownAt:8,status:'candidates',assetOwners:['ops'],ownerConflict:false,
  candidates:[{service:scope.service,deployment:'green',serviceOwnerStatus:'unknown',evidence:[link]}]};
const after = {...execution,slot:'worker',source:'agent',collectedAt:8,related:{request,impact}};
const row = {reference:'R1',kind:'created',before:null,after};
const snapshot = {...scope,status:'complete',validAt:[4,7],knownAt:[5,8],changes:[row]};
const actual = {status:'unknown',reason:'missing_snapshot',changes:[]};
async function read(synthetic,env='',pin) {
  const doc = {stage:'incident_brief',schema:'jjamtong.flow.v1',previous:'e'.repeat(64),
    evidence:{parallel:{resource_changes:{actual,synthetic,controls:{}}}}};
  const text = JSON.stringify(doc,(_,v) => v && typeof v === 'object' && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v);
  return (await readFlow(new Blob([text]),pin ?? createHash('sha256').update(text).digest('hex'),undefined,env)).changes;
}
(async () => {
  const [recorded,sample] = await read(snapshot);
  assert.deepEqual(recorded,{status:'unknown'});
  assert.deepEqual(sample,snapshot);
  assert.deepEqual((await read(snapshot,'east'))[1],{status:'mismatch'});
  for (const patch of [{environment:'east'},{validAt:6},{build:'v4'},{deployment:'blue'},{resource:['edge','node','43']}]) {
    const changed = {...after,related:{impact,request:{...request,...patch}}};
    const result = await read({...snapshot,changes:[{...row,after:changed}]});
    assert.equal(result[1].changes[0].after.related,null);
  }
  const other = {...after,related:{request,impact:{...impact,knownAt:9}}};
  assert.equal((await read({...snapshot,changes:[{...row,after:other}]}))[1].changes[0].after.related,null);
  await assert.rejects(read(snapshot,'','f'.repeat(64)));
  await assert.rejects(read({...snapshot,changes:[row,row]}));
  await assert.rejects(read({...snapshot,changes:[{...row,kind:'deleted'}]}));
  await assert.rejects(read({...snapshot,knownAt:[5,7]}));
  await assert.rejects(read({...snapshot,status:'restricted'}));
  assert.equal((await read({...snapshot,changes:[]}))[1].changes.length,0);
})().catch(error => { console.error(error); process.exitCode = 1; });
