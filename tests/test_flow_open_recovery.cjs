'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {bindFlowInputs} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = text => createHash('sha256').update(text).digest('hex');
const field = () => ({value:'',addEventListener(name,fn) { this[name] = fn; }});
const file = field(), pin = field(), refreshPin = field(), environment = field(), status = {};
let detail;
const result = {replaceChildren() { detail = null; }};
const verify = bindFlowInputs({file,pin,refreshPin,environment,status,result,panel:{isConnected:true}},
  data => { detail = data.digest; });
function choose(raw, expected = hash(raw)) {
  pin.value = expected;
  file.files = [new Blob([raw])];
  return file.change();
}
async function main() {
  const stored = {buildSha256:hash('b'),conflictingSpans:0,logSha256:hash('l'),matchedSpans:0,
    mismatchedSpans:0,rejectedBatches:0,sourceSha256:hash('s'),status:'unresolved',traces:[]};
  const schema = 'jjamtong.flow.v1', collectionSha256 = hash('c');
  const previous = hash(JSON.stringify({evidence:stored,previous:collectionSha256,schema,stage:'store'}));
  const doc = {evidence:{collectionSha256,origin:'recorded',relations:[],stored},previous,schema,stage:'join'};
  const good = JSON.stringify(doc);
  await choose(good);
  assert.equal(detail,hash(good));
  const pending = choose(JSON.stringify({...doc,stage:'private-stage'}));
  assert.equal(detail,null);
  await pending;
  assert.match(status.textContent,/지원하지 않는 형식.*join/);
  assert.doesNotMatch(status.textContent,/private-stage/);
  await choose('{private',hash('different'));
  assert.match(status.textContent,/지문이 일치하지/);
  await choose('{private');
  assert.match(status.textContent,/손상/);
  assert.doesNotMatch(status.textContent,/private/);
  file.files = [{size:1,async arrayBuffer(){throw new DOMException('private','NotAllowedError');}}];
  await file.change();
  assert.match(status.textContent,/읽기 권한/);
  assert.doesNotMatch(status.textContent,/private/);
  await choose(good,hash('wrong'));
  assert.equal(detail,null);
  pin.value = hash(good);
  environment.value = 'test';
  await verify();
  assert.match(status.textContent,/비교 환경/);
  environment.value = '';
  await pin.keydown({key:'Enter'});
  assert.equal(detail,hash(good));
}
main().catch(error => {console.error(error); process.exitCode = 1;});
