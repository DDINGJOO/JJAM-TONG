'use strict';
const assert = require('node:assert/strict');
const {compareJoinFiles,pairRecord,readPairRecord,bindFlowInputs} =
  require('../jjamtong/tools/evidence_web/static/unified.js');

const digest = c => c.repeat(64);
const request = id => ({traceSha256:digest(id),spanCount:1,startUnixNano:'100',endUnixNano:'110'});
const input = (id,traces,status='matched') => ({origin:'synthetic',digest:digest(id),
  stored:{buildSha256:digest('b'),status,traces},path:'private'});
const blob = value => new Blob([JSON.stringify(value)]);
async function main() {
  const first = input('1',[request('a'),request('c')]);
  const second = input('2',[request('c'),request('d')],'partial');
  const pair = compareJoinFiles(first,second);
  assert.match(pair.caption,/부분 수집/);
  for (const id of ['a','c','d']) {
    const record = await pairRecord(pair,digest(id));
    assert.deepEqual(Object.keys(record).sort(),['checksum','firstSha256','schema','secondSha256','traceSha256']);
    assert.equal(await readPairRecord(blob(record),pair),digest(id));
    await assert.rejects(readPairRecord(blob(record),compareJoinFiles(second,first)),/순서/);
    await assert.rejects(readPairRecord(blob({...record,traceSha256:digest('e')}),pair),/지문/);
    await assert.rejects(readPairRecord(blob({...record,path:'private'}),pair),/형식/);
  }
  await assert.rejects(readPairRecord(blob(await pairRecord(pair,digest('e'))),pair),/없습니다/);
  await assert.rejects(readPairRecord(new Blob([' '.repeat(4097)]),pair),/4 KiB/);
  assert.throws(()=>compareJoinFiles(first,{...second,stored:{...second.stored,buildSha256:digest('e')}}),/빌드/);
  const field = () => ({value:'',focus(){},addEventListener(k,fn){this[k]=fn;}});
  const file=field(),handoff=field(),restart=field(),pin=field(),status={};
  let cleared=0;
  bindFlowInputs({file,handoff,restart,pin,status,pairPin:field(),refreshPin:field(),environment:field(),
    result:{replaceChildren(){cleared++;}},panel:{isConnected:true}},()=>assert.fail());
  pin.value=first.digest;
  file.files=[blob({})];
  handoff.files=[blob({})];
  await handoff.change();
  await file.change();
  assert.match(status.textContent,/재수집 파일/);
  restart.click();
  assert.equal(pin.value,'');
  assert.equal(cleared,3);
}
main().catch(error=>{console.error(error);process.exitCode=1;});
