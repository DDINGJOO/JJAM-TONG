'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {bindFlowInputs} = require('../jjamtong/tools/evidence_web/static/unified.js');
const hash = s => createHash('sha256').update(s).digest('hex');
const json = obj => JSON.stringify(obj,(_,v) => v && typeof v === 'object' && !Array.isArray(v)
  ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v);
const schema = 'jjamtong.flow.v1', collectionSha256 = 'a'.repeat(64);
const stored = {buildSha256:'b'.repeat(64),logSha256:'c'.repeat(64),sourceSha256:'d'.repeat(64),
  conflictingSpans:0,matchedSpans:0,mismatchedSpans:0,rejectedBatches:0,traces:[],status:'unresolved'};
const previous = hash(json({schema,stage:'store',previous:collectionSha256,evidence:stored}));
const raw = json({schema,stage:'join',previous,evidence:{collectionSha256,stored,relations:[],origin:'recorded'}});
const blob = new Blob([raw]), digest = hash(raw);
function field() {
  return {value:'',addEventListener(key,fn) { this[key] = fn; }};
}
(async () => {
  const file = field(), pin = field(), environment = field(), refreshPin = field(), status = {};
  let shown;
  const verify = bindFlowInputs({file,pin,environment,refreshPin,status,panel:{isConnected:true},
    result:{replaceChildren() { shown = null; }}},data => { shown = data.digest; });
  const select = f => { file.files = [f]; return file.change(); };
  const edit = value => { pin.value = value; pin.input(); };
  const enter = () => pin.keydown({key:'Enter'});
  await verify();
  assert.match(status.textContent,/선택/);
  await select(blob);
  assert.match(status.textContent,/64자리/);
  edit(digest);
  await enter();
  assert.equal(shown,digest);
  edit('0'.repeat(64));
  assert.equal(shown,null);
  await verify();
  assert.match(status.textContent,/일치하지/);
  edit(digest);
  await verify();
  assert.equal(shown,digest);
  await select({size:1,arrayBuffer:async () => { throw new DOMException('','NotAllowedError'); }});
  assert.equal(shown,null);
  assert.match(status.textContent,/권한/);
  await select(blob);
  assert.equal(shown,digest);
  refreshPin.value = 'b'.repeat(64);
  refreshPin.input();
  await enter();
  assert.equal(shown,null);
  refreshPin.value = '';
  refreshPin.input();
  const pending = verify();
  edit('');
  await pending;
  assert.equal(shown,null);
  assert.match(status.textContent,/64자리/);
})().catch(error => {console.error(error); process.exitCode = 1;});
