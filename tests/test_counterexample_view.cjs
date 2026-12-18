'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFlow} = require('../jjamtong/tools/evidence_web/static/unified.js');

const missing = {status:'unknown',reason:'missing_link'};
const mismatch = {status:'mismatch',reason:'scope'};
const comparison = {status:'ready',reason:'threshold_met',reference:'move-17',
  cause:'unknown',origin:'syntheticControl',minimum:1,
  deployments:{before:'east',after:'west'},
  samples:{before:{A:'tracker'},after:{B:'reader',C:'probe'}}};
const empty = {...comparison,status:'insufficient',reason:'empty_phase',
  deployments:{after:'west'},samples:{before:{},after:{B:'reader'}}};
async function read(row, pin) {
  const doc = {schema:'jjamtong.flow.v1',stage:'pm_counterexample_readiness',previous:'d'.repeat(64),
    evidence:{actual:missing,synthetic:missing,syntheticControl:missing,comparison:row,
      screenInput:'c'.repeat(64),parallel:{},controls:{empty,build:mismatch,environment:mismatch,access:{status:'restricted'}}}};
  const text = JSON.stringify(doc,(_,v) => v && typeof v === 'object' && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v);
  return (await readFlow(new Blob([text]),pin ?? createHash('sha256').update(text).digest('hex'))).comparisons;
}
(async () => {
  const rows = await read(comparison);
  assert.match(rows[0].lines[0],/부족/);
  assert.deepEqual(rows[3].lines.slice(1),['변경 전 · 배포 east','요청 A · 출처 tracker',
    '변경 후 · 배포 west','요청 B · 출처 reader','요청 C · 출처 probe']);
  assert.match(rows[4].lines[0],/없는 구간/);
  assert.match(rows[5].lines[0],/일치하지/);
  assert.deepEqual(rows[7].lines,['접근 제한']);
  assert.ok(rows.slice(4).every(r => r.lines.length === 1));
  for (const change of [{minimum:2},{origin:'actual'},{cause:'confirmed'},
    {deployments:{before:'east'}},{samples:{before:{A:'one'},after:{A:'two'}}},
    {samples:{before:{A:''},after:{B:'ok'}}}]) {
    await assert.rejects(read({...comparison,...change}));
  }
  await assert.rejects(read(comparison,'0'.repeat(64)));
})().catch(error => {console.error(error);process.exitCode = 1;});
