'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFlow,orderedEvents} = require('../jjamtong/tools/evidence_web/static/unified.js');

const link = {source:'registry',kind:'declared',assetOwner:'team-a',collectedAt:3,validFrom:2,validUntil:20};
const row = {service:'cart',deployment:'canary',serviceOwnerStatus:'unknown',evidence:[link]};
const asset = {status:'candidates',organization:'lab',environment:'west',resource:['rack','node','x'],
  knownAt:3,validAt:2,assetOwners:['team-a'],ownerConflict:false,
  candidates:[row,{...row,deployment:'stable'}]};
const early = {source:'synthetic',reference:'X',occurredAt:1,knownAt:5,
  occurredPhase:'before',knownPhase:'after',delaySeconds:4};
const simultaneous = {...early,reference:'Y',occurredAt:2,knownAt:2,
  occurredPhase:'at',knownPhase:'at',delaySeconds:0};
const empty = {organization:'lab',environment:'west',resource:asset.resource,service:'cart',
  deployment:'stable',start:0,end:5,deployedAt:2,knownAt:5,status:'complete',events:[],count:0};
const timeline = {...empty,events:[early,simultaneous],count:2};
const controls = {empty,gap:{status:'partial',reason:'gap'},restricted:{status:'restricted'},
  otherEnvironment:{status:'mapping_unknown'}};
const actual = {impact:{status:'unknown',reason:'missing_scope',candidates:[]},requests:0,
  matchedSpans:0,sampleSha256:null,timeline:{status:'mapping_unknown'}};
function read(change = {},environment = '',recorded = actual,pin) {
  const doc = {schema:'jjamtong.flow.v1',stage:'event_timeline',previous:'d'.repeat(64),
    evidence:{actual:recorded,synthetic:{impact:asset,deploymentSource:'synthetic',timeline,controls,...change}}};
  const text = JSON.stringify(doc,(_,v) => v && typeof v === 'object' && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v);
  return readFlow(new Blob([text]),pin ?? createHash('sha256').update(text).digest('hex'),undefined,environment);
}
(async () => {
  const result = await read({},'west');
  assert.equal(result.impact.actual.status,'unknown');
  assert.deepEqual(orderedEvents(result.timeline.events,true),[simultaneous,early]);
  assert.deepEqual(orderedEvents(result.timeline.events,false),[early,simultaneous]);
  assert.deepEqual(result.timeline.events,[early,simultaneous]);
  assert.deepEqual(orderedEvents(orderedEvents(result.timeline.events,true),false),[early,simultaneous]);
  assert.deepEqual(orderedEvents([],true),[]);
  assert.equal((await read({timeline:empty})).timeline.count,0);
  const other = await read({},'east');
  assert.equal(other.impact.synthetic.status,'mismatch');
  assert.equal(other.timeline,undefined);
  for (const change of [{deploymentSource:'live'}, {controls:{...controls,restricted:empty}},
    {controls:{...controls,gap:{status:'complete'}}}, {impact:{status:'restricted',candidates:[]}}])
    await assert.rejects(read(change));
  for (const change of [{environment:'east'},{organization:'other'},{deployment:'missing'},
    {resource:['rack','node','y']},{service:'peer'},{deployedAt:3},{count:1},{knownAt:4},
    {events:[early,early]}, {events:Array(51).fill(early),count:51}])
    await assert.rejects(read({timeline:{...timeline,...change}}));
  for (const change of [{source:'live'},{delaySeconds:0},{knownPhase:'at'},{reference:'<raw>'},
    {occurredAt:-1,delaySeconds:6},{payload:'extra'}])
    await assert.rejects(read({timeline:{...timeline,events:[{...early,...change},simultaneous]}}));
  await assert.rejects(read({},'',{...actual,timeline}));
  await assert.rejects(read({},'',actual,'0'.repeat(64)));
})().catch(error => { console.error(error); process.exitCode = 1; });
