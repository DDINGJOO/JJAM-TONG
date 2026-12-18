'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {bindFlowInputs} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = text => createHash('sha256').update(text).digest('hex');
const field = () => ({value:'',addEventListener(name,fn) { this[name] = fn; }});
const file = field(), restart = field(), pin = field(), refreshPin = field(), environment = field();
let detail, focus, reads = 0;
pin.focus = () => { focus = pin; };
const status = {}, result = {replaceChildren() { detail = null; }};
const verify = bindFlowInputs({file,restart,pin,refreshPin,environment,status,result,panel:{isConnected:true}},
  data => { detail = data.digest; });

function sample(build) {
  const stored = {buildSha256:hash(build),conflictingSpans:0,logSha256:hash('l'),matchedSpans:0,
    mismatchedSpans:0,rejectedBatches:0,sourceSha256:hash('s'),status:'unresolved',traces:[]};
  const schema = 'jjamtong.flow.v1', collectionSha256 = hash('c');
  const previous = hash(JSON.stringify({evidence:stored,previous:collectionSha256,schema,stage:'store'}));
  return JSON.stringify({evidence:{collectionSha256,origin:'recorded',relations:[],stored},previous,schema,stage:'join'});
}
async function main() {
  const old = sample('one'), fresh = sample('two');
  pin.value = hash(old);
  file.files = [new Blob([old])];
  await file.change();
  assert.equal(detail,hash(old));
  restart.click();
  assert.equal(detail,null);
  assert.equal(focus,pin);
  for (const fail of [false,true]) {
    let finish;
    pin.value = hash(old);
    const bytes = new TextEncoder().encode(old);
    file.files = [{size:bytes.length,arrayBuffer() {
      reads++;
      return new Promise((resolve,reject) => {
        finish = () => fail ? reject(new Error('stale')) : resolve(bytes.buffer);
      });
    }}];
    const pending = file.change();
    environment.value = 'sandbox';
    refreshPin.value = hash('refresh');
    restart.click();
    assert.deepEqual([file,pin,refreshPin,environment].map(input => input.value),['','','','']);
    assert.match(status.textContent,/근거 파일을 선택/);
    pin.value = hash(fresh);
    const count = reads;
    await verify();
    assert.equal(reads,count);
    file.files = [new Blob([fresh])];
    await file.change();
    assert.equal(detail,hash(fresh));
    const message = status.textContent;
    finish();
    await pending;
    assert.equal(detail,hash(fresh));
    assert.equal(status.textContent,message);
  }
}
main().catch(error => {console.error(error); process.exitCode = 1;});
