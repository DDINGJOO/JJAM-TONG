'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFlow} = require('../jjamtong/tools/evidence_web/static/unified.js');

const encode = value => JSON.stringify(value, (_,v) => v && typeof v === 'object' && !Array.isArray(v)
  ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v);
const hash = value => createHash('sha256').update(encode(value)).digest('hex');
const schema = 'jjamtong.flow.v1';
const wrap = (previous,evidence) => ({schema,stage:'improve',previous,evidence});
const read = (doc,pin) => readFlow(new Blob([encode(doc)]),hash(doc),pin);
const id = 'd'.repeat(64);
const build = 'b'.repeat(64);
const gap = reason => ({status:'unknown',reason});

function example(change = () => {}) {
  const collection = {buildSha256:build, sourceSha256:'a'.repeat(64), logSha256:'c'.repeat(64),
    matchedSpans:2,mismatchedSpans:0,conflictingSpans:0,rejectedBatches:0,status:'matched',
    traces:[{traceSha256:id,spanCount:2,startUnixNano:'120',endUnixNano:'130'}]};
  const refresh = {collection,comparison:'unknown',missing:['deployment','beforeAfterSamples'],
    previousBuildSha256:build,previousCount:1,currentCount:1,status:'reused',
    delta:{added:[],removed:[],changed:[]}};
  const history = {analysisSha256:'e'.repeat(64),refresh,sampleSha256:hash([build,collection.traces])};
  change(refresh,history);
  const refreshSha256 = hash(wrap(history.analysisSha256,refresh));
  const relations = collection.traces.map(t => ({traceSha256:t.traceSha256,observation:'unknown',
    deployment:gap('missing_scope'),assets:gap('unverified_deployment'),events:gap('missing_scope'),
    missing:['org','environment','service','deployment','resource']}));
  return wrap(hash(wrap(refreshSha256,history)),{origin:'recorded',relations,refreshSha256,history});
}
async function main() {
  const original = example();
  const pin = original.evidence.refreshSha256;
  const checked = await read(original,pin);
  assert.equal(checked.verifiedRefresh,pin);
  assert.equal(checked.rows.length,1);
  for (const key of ['sourceSha256','logSha256']) {
    const other = example(r => { r.collection[key] = 'f'.repeat(64); });
    assert.equal(other.evidence.history.sampleSha256,original.evidence.history.sampleSha256);
    assert.notEqual(hash(other),hash(original));
    assert.equal((await read(other)).verifiedRefresh,undefined);
    await assert.rejects(read(other,pin));
    other.evidence.refreshSha256 = pin;
    await assert.rejects(read(other,pin));
  }
  for (const invalid of ['',null,pin+'0']) await assert.rejects(read(original,invalid));
}
main().catch(error => { console.error(error); process.exitCode = 1; });
