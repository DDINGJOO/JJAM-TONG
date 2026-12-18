'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {compareJoinFiles,reviewAgentPair} = require('../jjamtong/tools/evidence_web/static/unified.js');

const hash = c => c.repeat(64);
const trace = {traceSha256:hash('a'),spanCount:2,startUnixNano:'111',endUnixNano:'112'};
const input = (id,traces,status) => ({origin:'recorded',digest:hash(id),stored:{
  traces,status,buildSha256:hash('b'),sourceSha256:hash('c'),logSha256:hash(id)
}});
const first = input('1',[trace],'matched');
const second = input('2',[{...trace,spanCount:3}],'matched');
const side = file => ({fileSha256:file.digest,sourceSha256:hash('c'),logSha256:file.digest,
  coverage:file.stored.status,observation:file.stored.traces[0] ?? null});
const analysis = {status:'complete',buildSha256:hash('b'),first:side(first),second:side(second)};
function review(data,right=second,pin) {
  const pair = compareJoinFiles(first,right);
  const bytes = JSON.stringify(data,null,2);
  return reviewAgentPair(new Blob([bytes]),pin ?? createHash('sha256').update(bytes).digest('hex'),pair,pair.rows[0]);
}
async function main() {
  assert.match(await review(analysis),/대조 일치/);
  assert.match(await review(analysis,second,hash('f')),/지문이 다릅니다/);
  assert.match(await review({...analysis,first:analysis.second,second:analysis.first}),/순서/);
  assert.match(await review({...analysis,buildSha256:hash('d')}),/빌드 불일치/);
  for (const key of ['sourceSha256','logSha256']) {
    assert.match(await review({...analysis,second:{...analysis.second,[key]:hash('e')}}),/출처 불일치/);
  }
  for (const patch of [{spanCount:7},{startUnixNano:'110'},{endUnixNano:'115'}, {traceSha256:hash('d')}]) {
    const observation = {...trace,...patch};
    assert.match(await review({...analysis,first:{...analysis.first,observation}}),
      patch.traceSha256 ? /다른 요청/ : /관측 불일치/);
  }
  const restricted = await review({status:'authorization-restricted',first:analysis.first});
  assert.match(restricted,/조회 제한/);
  assert.doesNotMatch(restricted,/[a-f0-9]{64}/);
  assert.match(await review({status:'invalid-evidence'}),/분석 실패/);
  assert.match(await review({...analysis,status:'partial'}),/읽을 수 없습니다/);
  assert.match(await review({...analysis,extra:true}),/읽을 수 없습니다/);
  for (const right of [input('3',[],'unresolved'),input('4',[trace],'partial')]) {
    const data = {...analysis,status:'partial',second:side(right)};
    assert.match(await review(data,right),right.stored.traces.length ? /부분 수집/ : /재수집본 미관측/);
    assert.match(await review({...data,second:{...data.second,coverage:'matched'}},right),/관측 불일치/);
  }
  assert.match(await reviewAgentPair(null,''),/선택하세요/);
}
main().catch(error => { console.error(error); process.exitCode = 1; });
