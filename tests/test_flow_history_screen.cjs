'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFlow} = require('../jjamtong/tools/evidence_web/static/unified.js');

const encode = value => JSON.stringify(value, (_,v) => v && typeof v === 'object' && !Array.isArray(v)
  ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v);
const hash = value => createHash('sha256').update(encode(value)).digest('hex');
const schema = 'jjamtong.flow.v1';
const wrap = (previous,evidence) => ({schema,stage:'improve',previous,evidence});
const read = doc => readFlow(new Blob([encode(doc)]),hash(doc));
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
  const reused = await read(example());
  assert.match(reused.update,/새 표본 없음/);
  assert.equal(reused.rows.length,1);
  assert.match(reused.rows[0].lines[0],/배포 미확인/);
  const changed = await read(example(r => {
    r.status = 'different-build'; r.previousBuildSha256 = 'f'.repeat(64); r.delta = null;
  }));
  assert.match(changed.update,/이전 빌드와 다름/);
  const partial = await read(example(r => {
    r.status = r.collection.status = 'partial'; r.collection.rejectedBatches = 1; r.delta = null;
  }));
  assert.match(partial.update,/확인할 수 없/);
  const sorted = await read(example((r,h) => {
    r.status = 'recollected'; r.currentCount = 2; r.collection.matchedSpans = 4;
    const second = {...r.collection.traces[0],traceSha256:'1'.repeat(64)};
    r.collection.traces.push(second); r.delta.added.push(second.traceSha256);
    h.sampleSha256 = hash([build,[second,r.collection.traces[0]]]);
  }));
  assert.match(sorted.update,/추가 1건/);
  const mismatch = example();
  mismatch.evidence.origin = 'synthetic';
  const missing = gap('sample_mismatch');
  mismatch.evidence.relations = [{traceSha256:id,observation:'unknown',
    assets:missing,events:missing,deployment:missing}];
  assert.match((await read(mismatch)).rows[0].lines[0],/표본 불일치/);
  for (const mutate of [
    r => r.collection.traces[0].endUnixNano = '131',
    r => r.collection.buildSha256 = r.previousBuildSha256 = 'a'.repeat(64),
    r => r.delta.changed.push(id), r => r.comparison = 'confirmed', r => r.currentCount++
  ]) await assert.rejects(read(example(mutate)));
  const broken = example();
  broken.evidence.refreshSha256 = '0'.repeat(64);
  await assert.rejects(read(broken));
  broken.stage = 'join';
  await assert.rejects(read(broken));
}
main().catch(error => { console.error(error); process.exitCode = 1; });
