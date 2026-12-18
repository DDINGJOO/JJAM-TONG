'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {bindFlowInputs,verificationRecord} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = text => createHash('sha256').update(text).digest('hex');
const field = () => ({value:'',focus(){},addEventListener(name,fn){this[name]=fn;}});
const file=field(), restart=field(), pin=field(), refreshPin=field(), environment=field(), download=field();
const status={}, saved=[];
bindFlowInputs({file,restart,pin,refreshPin,environment,status,download,
  result:{replaceChildren(){}},panel:{isConnected:true}},() => {status.textContent='확인';},r => saved.push(r));

function sample(partial) {
  const traceSha256=hash('trace');
  const stored={buildSha256:hash('b'),conflictingSpans:0,logSha256:hash('log'),matchedSpans:1,
    mismatchedSpans:0,rejectedBatches:partial?1:0,sourceSha256:hash('source'),status:partial?'partial':'matched',
    traces:[{endUnixNano:'2',spanCount:1,startUnixNano:'1',traceSha256}]};
  const schema='jjamtong.flow.v1', collectionSha256=hash('collection');
  const previous=hash(JSON.stringify({evidence:stored,previous:collectionSha256,schema,stage:'store'}));
  const gap=reason => ({reason,status:'unknown'});
  const relations=[{assets:gap('unverified_deployment'),deployment:gap('missing_scope'),events:gap('missing_scope'),
    missing:['org','environment','service','deployment','resource'],observation:'unknown',traceSha256}];
  return JSON.stringify({evidence:{collectionSha256,origin:'recorded',relations,stored},previous,schema,stage:'join'});
}
function choose(text,expected=hash(text)) {
  pin.value=expected;
  file.files=[new Blob([text])];
  return file.change();
}
function blocked() {
  assert.equal(download.disabled,true);
  download.click();
  assert.equal(saved.length,0);
}
async function main() {
  blocked();
  const raw=sample(true);
  for (const input of [pin,refreshPin,environment]) {
    await choose(raw);
    assert.match(status.textContent,/파일 검증 성공.*자료 범위 부분/);
    assert.equal(download.disabled,false);
    download.click();
    assert.deepEqual(saved.pop(),{schema:'jjamtong.verification.v1',fileSha256:hash(raw),
      verification:'verified',coverage:'partial'});
    input.value='x';
    input.input();
    blocked();
    input.value='';
  }
  await choose(raw,hash('wrong'));
  blocked();
  await choose(raw.replace('"join"','"unsupported"'));
  blocked();
  await choose(raw);
  file.files=[{size:1,async arrayBuffer(){throw new DOMException('denied','NotAllowedError');}}];
  await file.change();
  assert.match(status.textContent,/읽기 권한/);
  blocked();
  let finish;
  const bytes=new TextEncoder().encode(raw);
  file.files=[{size:bytes.length,arrayBuffer:()=>new Promise(resolve=>{finish=()=>resolve(bytes.buffer);})}];
  const pending=file.change();
  blocked();
  await choose(sample(false));
  finish();
  await pending;
  download.click();
  assert.deepEqual(saved.pop(),{schema:'jjamtong.verification.v1',fileSha256:hash(sample(false)),
    verification:'verified',coverage:'full'});
  restart.click();
  blocked();
  assert.deepEqual(verificationRecord({digest:hash(raw),verifiedRefresh:hash('verified'),update:'excluded'}),
    {schema:'jjamtong.verification.v1',fileSha256:hash(raw),verification:'verified',
      coverage:'unknown',refreshSha256:hash('verified')});
}
main().catch(error=>{console.error(error);process.exitCode=1;});
