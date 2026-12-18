'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFlow} = require('../jjamtong/tools/evidence_web/static/unified.js');

const link = {source:'registry',kind:'declared',assetOwner:'team-a',collectedAt:3,validFrom:2,validUntil:20};
const row = {service:'cart',deployment:'canary',serviceOwnerStatus:'unknown',evidence:[link]};
const asset = {status:'candidates',organization:'lab',environment:'west',resource:['rack','node','x'],
  knownAt:3,validAt:2,assetOwners:['team-a'],ownerConflict:false,
  candidates:[row,{...row,deployment:'stable'}]};
const missing = {status:'unknown',reason:'missing_scope',candidates:[]};
function read(impact,environment,pin) {
  const doc = {schema:'jjamtong.flow.v1',stage:'asset_impact',previous:'b'.repeat(64),
    evidence:{actual:{impact:missing,matchedSpans:3,requests:2,sampleSha256:'a'.repeat(64)},synthetic:{impact}}};
  const text = JSON.stringify(doc,(_,v) => v && typeof v === 'object' && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v);
  return readFlow(new Blob([text]),pin ?? createHash('sha256').update(text).digest('hex'),undefined,environment);
}
(async () => {
  const {impact} = await read(asset,'west');
  assert.deepEqual(impact.actual,missing);
  assert.deepEqual(impact.synthetic,asset);
  assert.deepEqual((await read(asset,'east')).impact.synthetic,{status:'mismatch'});
  const peer = {...row,service:'inventory/api',deployment:'region/green',
    evidence:[{...link,source:'asset registry',assetOwner:'team-b'}]};
  const shared = {...asset,assetOwners:['team-a','team-b'],ownerConflict:true,candidates:[row,peer]};
  assert.deepEqual((await read(shared)).impact.synthetic,shared);
  const limit = {...asset,candidates:Array.from({length:50},(_,i) => ({...row,deployment:'v'+i}))};
  limit.candidates[0].evidence = Array.from({length:20},(_,i) => ({...link,source:'s'+i}));
  limit.candidates[0].service = 'x'.repeat(96);
  assert.deepEqual((await read(limit)).impact.synthetic,limit);
  const restricted = {status:'restricted',candidates:[]};
  assert.deepEqual((await read(restricted)).impact.synthetic,restricted);
  const partial = {...asset,status:'partial',reason:'incomplete_mapping',assetOwners:[],
    candidates:[{...row,evidence:[{...link,assetOwner:null}]}]};
  assert.deepEqual((await read(partial)).impact.synthetic,partial);
  const empty = {...asset,status:'unknown',reason:'no_matching_link',assetOwners:[],candidates:[]};
  assert.deepEqual((await read(empty)).impact.synthetic,empty);
  for (const invalid of [{...asset,ownerConflict:true},{...asset,candidates:[row,row]},
    {...shared,ownerConflict:false},{...limit,candidates:[...limit.candidates,row]},
    {...asset,candidates:[{...row,evidence:[...limit.candidates[0].evidence,link]}]},
    ...[' ',' padded','x'.repeat(97),'bad\nvalue'].map(service => ({...asset,candidates:[{...row,service}]})),
    {...restricted,resource:asset.resource},{...asset,assetOwners:['other']},
    {...asset,candidates:[{...row,serviceOwnerStatus:'confirmed'}]},
    ...[{validUntil:2},{collectedAt:4},{extra:'field'},{assetOwner:null}].map(change =>
      ({...asset,candidates:[{...row,evidence:[{...link,...change}]}]}))]) {
    await assert.rejects(read(invalid),/Invalid flow/);
  }
  await assert.rejects(read(asset,'west','f'.repeat(64)),/Fingerprint mismatch/);
  await assert.rejects(readFlow({size:524289},'a'.repeat(64)),/512 KiB/);
  console.log('impact view checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
