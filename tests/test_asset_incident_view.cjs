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
const references = ['one','two'].map(source => ({sourceSha256:sha(source),referenceSha256:sha('same')}));
const row = {...empty,count:2,references};
async function read(synthetic,pin) {
  const text = encode({schema:'jjamtong.flow.v1',stage:'pm_ux_asset_drilldown',previous:sha('parent'),
    evidence:{actual:{collectionSha256:sha('c'),joinSha256:sha('j'),storeSha256:sha('s'),
      requests:1,spans:2,status:'matched'},parallel:{pm_core_asset_incidents:{access,actual,empty,gap,synthetic}}}});
  return (await readFlow(new Blob([text]),pin || sha(text))).assets;
}
(async () => {
  const result = await read(row);
  assert.equal(result.partial,true);
  assert.equal(result.recorded.join,sha('j'));
  assert.deepEqual([...result.lines,...result.incident.lines.slice(0,-1)].map(x => x.split(' ').at(-1)),
    ['t','b','d','disk','origin','same','one','same','two'].map(sha));
  assert.match((await read(empty)).incident.caption,/0건/);
  for (const [control,label] of [[access,/권한/],[gap,/공백/]]) {
    const view = await read(control);
    assert.match(view.lines[0],label);
    assert.equal(view.incident,undefined);
  }
  for (const change of [{origin:'recorded'},{count:0},{status:'restricted'},{match:'cause'},
    {references:[references[0],references[0]]},{selection:{...selection,assetSha256:'x'}},
    {references:[references[0],{...references[1],body:'hidden'}]}])
    await assert.rejects(read({...row,...change}));
  await assert.rejects(read(row,sha('wrong')),/mismatch/);
})().catch(e => { console.error(e); process.exitCode = 1; });
