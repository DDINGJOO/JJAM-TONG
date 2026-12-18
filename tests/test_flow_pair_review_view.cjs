'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {compareJoinFiles,bindFlowInputs,readFlow} = require('../jjamtong/tools/evidence_web/static/unified.js');
const encode = value => JSON.stringify(value, (_,v) => v && typeof v === 'object' && !Array.isArray(v)
  ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v);
const hash = value => createHash('sha256').update(encode(value)).digest('hex');
const digest = c => c.repeat(64);
const gap = reason => ({status:'unknown',reason});
function fixture(ids, partial=false, build='b') {
  const traces = ids.map(([id,spanCount,end]) => ({traceSha256:digest(id),spanCount,
    startUnixNano:'1700000000000000000',endUnixNano:'170000000000000000'+end}));
  const stored = {traces,matchedSpans:traces.reduce((n,t)=>n+t.spanCount,0),conflictingSpans:0,
    mismatchedSpans:0,rejectedBatches:Number(partial),sourceSha256:digest('a'),logSha256:digest('c'),
    buildSha256:digest(build),status:traces.length ? partial ? 'partial' : 'matched' : 'unresolved'};
  const relations = traces.map(({traceSha256})=>({traceSha256,observation:'unknown',
    deployment:gap('missing_scope'),assets:gap('unverified_deployment'),events:gap('missing_scope'),
    missing:['org','environment','service','deployment','resource']}));
  const schema='jjamtong.flow.v1', collectionSha256=digest('f');
  return {schema,stage:'join',previous:hash({schema,stage:'store',previous:collectionSha256,evidence:stored}),
    evidence:{stored,collectionSha256,relations,origin:'recorded'}};
}
const fileOf = doc => new Blob([encode(doc)]);
const read = doc => readFlow(fileOf(doc),hash(doc));
async function main() {
  const doc=fixture([['1',2,2],['2',1,1],['3',2,3]]);
  const first=await read(doc);
  const second=await read(fixture([['3',1,3],['4',3,4],['1',2,3]],true));
  const pair=compareJoinFiles(first,second);
  assert.match(pair.caption,/부분 수집/);
  assert.deepEqual(pair.rows.map(r=>r.label),['요약 변경','첫 파일에만 관측','요약 변경','재수집본에만 관측']);
  assert.equal(pair.rows[0].after.endUnixNano,'1700000000000000003');
  assert.ok(compareJoinFiles(first,first).rows.every(r=>r.label==='요약 일치'));
  const empty=await read(fixture([]));
  assert.match(compareJoinFiles(empty,empty).caption,/관측된 요청이 없습니다/);
  const other=await read(fixture([],false,'e'));
  assert.throws(()=>compareJoinFiles(first,other),/빌드 불일치/);
  assert.throws(()=>compareJoinFiles(first,{...second,origin:'synthetic'}),/출처/);
  const field=()=>({value:'',focus(){},addEventListener(k,fn){this[k]=fn;}});
  const file=field(),pairFile=field(),pin=field(),pairPin=field(),restart=field(),download=field(),status={};
  let shown;
  bindFlowInputs({file,pairFile,pin,pairPin,restart,download,status,refreshPin:field(),environment:field(),
    result:{replaceChildren(){shown=false;}},panel:{isConnected:true}},()=>{shown=true;});
  pin.value=hash(doc);
  file.files=[fileOf(doc)];
  await file.change();
  assert.ok(shown && !download.disabled);
  pairFile.files=[fileOf(doc)];
  pairPin.value=digest('e');
  await pairFile.change();
  assert.match(status.textContent,/지문이 일치하지/);
  assert.ok(!shown && download.disabled);
  pairFile.files=[{size:1,async arrayBuffer(){throw new DOMException('denied','NotReadableError');}}];
  await pairFile.change();
  assert.match(status.textContent,/읽기 권한/);
  restart.click();
  assert.ok(!shown && download.disabled && !pairPin.value && !pin.value);
}
main().catch(error=>{console.error(error);process.exitCode=1;});
