'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFlow} = require('../jjamtong/tools/evidence_web/static/unified.js');

const encode = value => JSON.stringify(value, (_,v) => v && typeof v === 'object' && !Array.isArray(v)
  ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v);
const digest = text => createHash('sha256').update(text).digest('hex');
const traceSha256 = 'a'.repeat(64);
const stored = {buildSha256:'b'.repeat(64), sourceSha256:'c'.repeat(64), logSha256:'d'.repeat(64),
  matchedSpans:2, mismatchedSpans:0, rejectedBatches:0, conflictingSpans:0, status:'matched',
  traces:[{traceSha256,spanCount:2,startUnixNano:'1000000000000000001',endUnixNano:'1000000000000000002'}]};
const relation = {traceSha256,observation:'candidate',
  deployment:{status:'match',reason:null,deploymentSha256:'e'.repeat(64)},
  assets:{status:'complete',count:2,sharedCount:1}, events:{status:'restricted'}};
function sample(data=stored,relations=[relation],origin='synthetic') {
  const schema = 'jjamtong.flow.v1';
  const collectionSha256 = 'f'.repeat(64);
  const previous = digest(encode({schema,stage:'store',previous:collectionSha256,evidence:data}));
  return {schema,stage:'join',previous,evidence:{collectionSha256,origin,stored:data,relations}};
}
function read(doc, pin) {
  const raw = encode(doc);
  return readFlow(new Blob([raw]),pin ?? digest(raw));
}
async function main() {
  const result = await read(sample());
  assert.match(result.rows[0].lines[1], /공유 1개/);
  assert.match(result.rows[0].lines[2], /권한 제한/);
  for (const [reason,label] of Object.entries({gap:'수집 공백',delayed:'수집 지연',timeout:'조회 시간 초과',
      invalid_origin:'출처 정보 오류',ambiguous_source:'출처 불명확',replica_conflict:'복제본 간 충돌'})) {
    const row = await read(sample(stored,[{...relation,events:{status:'partial',reason}}]));
    assert.equal(row.rows[0].lines[2], '사건 부분 수집 · ' + label + ' · 전체 건수 미확인');
  }
  const partial = await read(sample({...stored,status:'partial',mismatchedSpans:1}));
  assert.equal(partial.stored.status,'partial');
  const empty = {...stored,traces:[],matchedSpans:0,status:'unresolved'};
  assert.deepEqual((await read(sample(empty,[],'recorded'))).rows,[]);
  const mismatch = await read(sample({...empty,status:'mismatch',mismatchedSpans:2},[],'recorded'));
  assert.equal(mismatch.stored.status,'mismatch');
  const gap = reason => ({status:'unknown',reason});
  const other = {...relation,observation:'mismatch',deployment:gap('observation_mismatch'),
    assets:gap('unverified_deployment'),events:gap('unverified_observation')};
  assert.match((await read(sample(stored,[other]))).rows[0].lines[0],/불일치/);
  await assert.rejects(read(sample(), '0'.repeat(64)));
  await assert.rejects(read({...sample(),stage:'store'}));
  await assert.rejects(read(sample(stored,[relation],'recorded')));
  await assert.rejects(read(sample(stored,[{...relation,traceSha256:'9'.repeat(64)}])));
  await assert.rejects(read(sample(stored,[{...other,events:{status:'complete',count:1}}])));
  await assert.rejects(read(sample(stored,[{...relation,events:{status:'restricted',count:0}}])));
  await assert.rejects(read(sample({...stored,matchedSpans:1})));
  await assert.rejects(read(sample({...stored,raw:'private'})));
  const changed = sample({...stored});
  changed.evidence.stored.buildSha256 = '8'.repeat(64);
  await assert.rejects(read(changed));
  let touched = false;
  await assert.rejects(readFlow({size:524289,arrayBuffer(){ touched=true; }},traceSha256));
  assert.equal(touched,false);
  console.log('flow screen checks passed');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
