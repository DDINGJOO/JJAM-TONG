'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {read, MAX_BYTES} = require('../jjamtong/tools/evidence_web/static/trace-call-graph.js');
const report = require('../docs/experiments/boot-method-evidence-results.json');
const sha = text => createHash('sha256').update(text).digest('hex');
const file = value => new Blob([value]);
const bytes = value => JSON.stringify(value);
function fixture(analyzer = 'wala') {
  const g = structuredClone(report.graphs[analyzer]), t = structuredClone(report.trace);
  const snapshot = report.staticSnapshots.find(row => row.analysisRunId === report.analysisRunId);
  const a = {read:true, tenant:g.request.ref.tenant, traceTenant:g.request.ref.tenant, analyzer,
    traceId:t.traceId, analysisRunId:report.analysisRunId, indexSha256:report.indexSha256,
    analysisConfigSha256:snapshot.configSha256, telemetryConfigSha256:report.telemetryConfigSha256,
    buildIdentity:structuredClone(report.buildIdentity)};
  return {g,t,a};
}
function files({g,t,a}) {
  return [file(bytes({graphSha256:sha(bytes(g)), traceSha256:sha(bytes(t)), ...a})),
    file(bytes(g)), file(bytes(t))];
}
const run = f => read(files(f));

test('Boot WALA projection preserves distinct pairs, call sites, observed spans and partial provenance', async () => {
  const result = await run(fixture());
  assert.equal(result.status,'PARTIAL');
  assert.equal(result.pairs.length,15);
  assert.equal(result.pairs.flatMap(row => row.calls).length,16);
  assert.equal(result.observed.length,9);
  assert.equal(result.both.length,3);
  assert.equal(result.graphStatus,'PARTIAL');
  assert.equal(result.traceStatus,'PARTIAL');
  assert.ok(result.observed.some(row => !row.target));
  assert.ok(result.both.every(row => row.seen.length && !row.source.includes('validate') && !row.target.includes('validate')));
  assert.deepEqual(result.reasons.sort(), ['ANALYZER_UNRESOLVED','PARENT_EXTERNAL_OR_NOT_COLLECTED','TRACE_SYMBOL']);
  assert.ok(!JSON.stringify(result).includes('https://'));
  assert.ok((await run(fixture('javaparser'))).pairs.length);
});

test('other real build, trace selection, scope, complete identity and exact bytes each fail closed', async () => {
  for (const [change,status] of [
    [f=>f.a.buildIdentity=report.otherSnapshot.buildIdentity,'MISMATCH'],
    [f=>f.a.traceId='b'.repeat(32),'MISMATCH'], [f=>f.a.tenant='different','DENIED'],
    [f=>f.a.traceTenant='different','DENIED'], [f=>f.a.read=false,'DENIED'],
    [f=>delete f.a.traceTenant,'UNKNOWN'], [f=>f.a.graphSha256=undefined,'UNKNOWN'],
    [f=>f.a.analysisConfigSha256='a'.repeat(64),'MISMATCH'],
    [f=>f.t.spans[1].resource.configSha256='a'.repeat(64),'MISMATCH'],
    [f=>f.g.request.ref.run_id='another','MISMATCH'],[f=>f.a.analyzer='javaparser','MISMATCH'],
    [f=>f.t.indexSha256='e'.repeat(64),'MISMATCH'], [f=>f.t.spans[2].traceId='e'.repeat(32),'MISMATCH'],
    ...Object.keys(report.buildIdentity).map(k => [f=>f.a.buildIdentity[k]='a'.repeat(64),'MISMATCH'])
  ]) {
    const f = fixture(); change(f);
    assert.deepEqual(await run(f),{status},String(change));
  }
  for (const i of [1,2]) {
    const input = files(fixture());
    input[i] = file(await input[i].text() + ' ');
    assert.deepEqual(await read(input), {status:'MISMATCH'});
  }
});

test('no implicit approval, no oversize read or disclosure on failed read', async () => {
  let reads = 0;
  const blocked = {size:20, arrayBuffer:async()=>{reads++; throw Error('private/path');}};
  assert.deepEqual(await read([null,blocked,blocked]),{status:'UNKNOWN'});
  const f = fixture(); f.a.read=false;
  assert.deepEqual(await read([files(f)[0],blocked,blocked]),{status:'DENIED'});
  assert.equal(reads,0);
  const [a,g] = files(fixture());
  assert.deepEqual(await read([a,g,{...blocked,size:MAX_BYTES+1}]), {status:'PARTIAL', reasons:['TRACE_BYTES']});
  assert.equal(reads,0);
  assert.deepEqual(await read([a,g,blocked]),{status:'ERROR'});
  assert.equal(reads,1);
  const raw = '{"read":false,'+(await a.text()).slice(1);
  assert.deepEqual(await read([file(raw),g,blocked]),{status:'UNKNOWN'});
  assert.equal(reads,1);
});

test('missing or contradictory parents, cycles and aggregate flows are not direct observations', async () => {
  for (const change of [t=>t.edges.pop(), t=>t.edges.push(t.edges[0]), t=>delete t.spans[0].parentSpanId,
    t=>t.edges[0].relation='link', t=>t.edges[0].parentState='external-or-not-collected',
    t=>{ t.edges[0].parentSpanId=t.spans[0].parentSpanId=t.spans[0].spanId; }]) {
    const f=fixture(); change(f.t);
    assert.deepEqual(await run(f),{status:'UNKNOWN'});
  }
  assert.deepEqual(await run({...fixture(),t:{schema:'jjamtong.flow.v1',summary:{}}}),{status:'UNSUPPORTED'});
  const f=fixture(); f.t.spans=Array(101).fill(f.t.spans[0]);
  assert.deepEqual(await run(f),{status:'PARTIAL',reasons:['TRACE_LIMIT']});
  const b=fixture(); b.g.request.max_edges=2;
  assert.deepEqual(await run(b),{status:'PARTIAL',reasons:['GRAPH_LIMIT']});
});

test('a second candidate breaks exact correspondence but not direct parentage', async () => {
  const f=fixture();
  for (const s of f.t.spans) {
    if (s.symbolCandidates.length === 1) {
      s.symbolCandidates.push({...s.symbolCandidates[0],descriptor:'(J)V'});
    }
  }
  const result=await run(f);
  assert.equal(result.both.length,0);
  assert.equal(result.observed.length,9);
});

test('renamed build, distinct overloads and repeated observations use direct tuple identities', async () => {
  const f=fixture(), {g,t,a}=f;
  const module='edge-worker', type='lab.Outer$Part';
  const symbols=['()V','(IJ)V'].map((descriptor,i) => ({module,class:type,name:i?'finish':'visit',descriptor}));
  const tuples=symbols.map(s=>[s.module,s.class,s.name,s.descriptor]);
  g.request.root=tuples[0]; g.methods=tuples;
  g.calls=[{kind:'possible-call',caller:symbols[0],target:symbols[1],bytecodeIndex:8}];
  g.status='STATIC_CANDIDATES'; g.reasons=[];
  a.buildIdentity.module=t.buildIdentity.module=module;
  t.spans=t.spans.slice(0,3);
  t.spans.forEach((s,i)=>{
    const symbol=symbols[i?1:0];
    s.resource.module=module; s.class=type; s.method=symbol.name;
    s.parentSpanId=i?t.spans[0].spanId:null;
    s.symbolCandidates=[symbol]; s.symbolStatus='unique-name-resolved';
  });
  t.edges=t.spans.slice(1).map(s=>({parentSpanId:s.parentSpanId,childSpanId:s.spanId,
    relation:'observed-span-parent',parentState:'collected'}));
  t.collectionReasons=[]; t.status='OBSERVED'; t.rejected=[];
  const result=await run(f);
  assert.equal(result.observed.length,2);
  assert.equal(result.both.length,1);
  assert.equal(result.both[0].seen.length,2);
  g.methods.push([module,type,'visit','(J)V']);
  const conflict=await run(f);
  assert.equal(conflict.both.length,0);
  assert.equal(conflict.observed.length,2);
});

test('a collected root has zero relations even when collection was capped', async () => {
  const f=fixture();
  f.t.spans=[{...f.t.spans[0],parentSpanId:null}];
  f.t.edges=[]; f.t.collectionReasons=['PER_TRACE_RECORD_LIMIT'];
  const capped=await run(f);
  assert.equal(capped.status,'PARTIAL');
  assert.ok(capped.reasons.includes('PER_TRACE_RECORD_LIMIT'));
  assert.equal(capped.observed.length,0);
  assert.equal(capped.pairs.length,15);
  f.t.collectionReasons=[]; f.t.status='OBSERVED';
  const root=await run(f);
  assert.equal(root.traceStatus,'OBSERVED');
  assert.equal(root.observed.length,0);
  f.t.spans[0].parentSpanId='abcdef0123456789';
  assert.deepEqual(await run(f),{status:'UNKNOWN'});
});

test('JavaParser constructor references remain static, diagnostics are allowlisted', async () => {
  const f=fixture('javaparser');
  const call=structuredClone(f.g.calls[0]);
  call.kind='declared-constructor-call';
  call.target={...call.target,name:'<init>',descriptor:'()V'};
  const {module,class:type,name,descriptor}=call.target;
  f.g.methods.push([module,type,name,descriptor]);
  f.g.calls.push(call);
  f.g.reasons.push('/private/diagnostic');
  const result=await run(f);
  assert.ok(result.pairs.some(row=>row.target.includes('<init>')));
  assert.ok(!JSON.stringify(result).includes('/private/'));
  assert.ok(result.reasons.includes('ANALYZER_UNRESOLVED'));
});

test('unresolved producers disclose only confirmed causes after authorization', async () => {
  const f=fixture();
  Object.assign(f.g,{status:'UNRESOLVED',methods:[],calls:[],coverage:{},reasons:['TIME_BUDGET','/private']});
  assert.deepEqual(await run(f),{status:'UNKNOWN',reasons:['TIME_BUDGET']});
  Object.assign(f.t,{status:'UNRESOLVED',spans:[],edges:[],
    rejected:[{spanId:f.t.spans[0].spanId,reason:'TELEMETRY_CONFIG_MISMATCH'}],
    collectionReasons:['TELEMETRY_CONFIG_MISMATCH','NO_MATCHING_SPANS']});
  assert.deepEqual(await run(f),{status:'UNKNOWN',
    reasons:['TIME_BUDGET','TELEMETRY_CONFIG_MISMATCH','NO_MATCHING_SPANS']});
  f.g=fixture().g;
  assert.deepEqual(await run(f),{status:'UNKNOWN',
    reasons:['TELEMETRY_CONFIG_MISMATCH','NO_MATCHING_SPANS']});
  f.a.buildIdentity=report.otherSnapshot.buildIdentity;
  assert.deepEqual(await run(f),{status:'MISMATCH'});
  f.a.read=false;
  assert.deepEqual(await run(f),{status:'DENIED'});
});
