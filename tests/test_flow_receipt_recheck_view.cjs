'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {bindFlowInputs} = require('../jjamtong/tools/evidence_web/static/unified.js');

const encode = value => JSON.stringify(value, (_,v) => v && typeof v === 'object' && !Array.isArray(v)
  ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v);
const hash = value => createHash('sha256').update(encode(value)).digest('hex');
const schema = 'jjamtong.flow.v1';
const wrap = (previous,evidence) => ({schema,stage:'improve',previous,evidence});
const id = 'd'.repeat(64);
const build = 'b'.repeat(64);
const gap = reason => ({status:'unknown',reason});

function example() {
  const collection = {buildSha256:build, sourceSha256:'a'.repeat(64), logSha256:'c'.repeat(64),
    matchedSpans:2,mismatchedSpans:0,conflictingSpans:0,rejectedBatches:0,status:'matched',
    traces:[{traceSha256:id,spanCount:2,startUnixNano:'120',endUnixNano:'130'}]};
  const refresh = {collection,comparison:'unknown',missing:['deployment','beforeAfterSamples'],
    previousBuildSha256:build,previousCount:1,currentCount:1,status:'reused',
    delta:{added:[],removed:[],changed:[]}};
  const history = {analysisSha256:'e'.repeat(64),refresh,sampleSha256:hash([build,collection.traces])};
  const refreshSha256 = hash(wrap(history.analysisSha256,refresh));
  const relations = collection.traces.map(t => ({traceSha256:t.traceSha256,observation:'unknown',
    deployment:gap('missing_scope'),assets:gap('unverified_deployment'),events:gap('missing_scope'),
    missing:['org','environment','service','deployment','resource']}));
  return wrap(hash(wrap(refreshSha256,history)),{origin:'recorded',relations,refreshSha256,history});
}

async function main() {
  const field = () => ({value:'',focus(){},addEventListener(type,fn){this[type]=fn;}});
  const file=field(),receipt=field(),pin=field(),refreshPin=field(),restart=field(),download=field();
  let detail, saved;
  const status={};
  const verify=bindFlowInputs({file,receipt,pin,refreshPin,restart,download,environment:field(),status,
    result:{replaceChildren(){detail=null;}},panel:{isConnected:true}},data=>{detail=data;},r=>{saved=r;});
  const doc=example();
  const record={schema:'jjamtong.verification.v1',verification:'verified',coverage:'full',
    fileSha256:hash(doc),refreshSha256:doc.evidence.refreshSha256};
  async function choose(blob) {
    receipt.files=blob ? [blob] : [];
    await receipt.change();
  }
  const load = item => choose(new Blob([JSON.stringify(item)]));
  function blocked() {
    assert.equal(detail,null);
    assert.equal(download.disabled,true);
    saved=null;
    download.click();
    assert.equal(saved,null);
  }
  await load(record);
  file.files=[new Blob([encode(doc)])];
  await file.change();
  blocked();
  assert.equal(pin.value,'');
  pin.value=hash(doc);
  await verify();
  blocked();
  assert.match(status.textContent,/갱신 지문/);
  refreshPin.value=record.refreshSha256;
  await verify();
  assert.equal(detail.rows.length,1);
  download.click();
  assert.deepEqual(saved,record);
  await load({...record,coverage:'unknown'});
  blocked();
  assert.match(status.textContent,/미확인.*전체/);
  for (const patch of [{schema:'future'},{fileSha256:build},{refreshSha256:id},
                       {verification:'other'},{extra:1},{coverage:['full']}]) {
    await load({...record,...patch});
    blocked();
  }
  await choose(new Blob(['{']));
  blocked();
  await choose();
  blocked();
  await load(record);
  assert.ok(detail);
  await choose({size:2,async arrayBuffer(){throw new DOMException('denied','NotAllowedError');}});
  blocked();
  assert.match(status.textContent,/읽기 권한/);
  let finish;
  const bytes=new TextEncoder().encode(JSON.stringify(record));
  const pending=choose({size:bytes.length,arrayBuffer:()=>new Promise(done=>{finish=()=>done(bytes.buffer);})});
  receipt.cancel();
  finish();
  await pending;
  blocked();
  restart.click();
  blocked();
  pin.value=hash(doc);
  await file.change();
  assert.equal(detail.rows.length,1);
  assert.equal(download.disabled,false);
}
main().catch(error=>{console.error(error);process.exitCode=1;});
