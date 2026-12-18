'use strict';
const assert = require('node:assert/strict');
const {dependencyComparison} = require('../jjamtong/tools/evidence_web/static/unified.js');
const h = c => c.repeat(64);
const first = {occurredAt:2,outcome:'failure',referenceSha256:h('1')};
const last = {...first,occurredAt:7,referenceSha256:h('2')};
const follow = {knownAt:8,selectedPeerFailure:first,deployments:[{references:[last]}]};
const a = {occurredAt:2,collectedAt:3,assetSha256:h('1'),assetSourceSha256:h('2'),
  buildIdentitySha256:h('3'),callSha256:h('4'),callSourceSha256:h('5'),deploymentSha256:h('6'),
  generationSha256:h('7'),linkSourceSha256:h('8'),workloadSha256:h('9')};
const b = {...a,occurredAt:7,collectedAt:7,callSourceSha256:h('a'),buildIdentitySha256:h('b')};
const common = {origin:'synthetic',knownAt:8,selectedPeerFailure:first,selectedRecurrence:last,causation:'unknown',status:'complete'};
const serviceSha256 = h('c');
const delta = {...common,services:[{serviceSha256:h('e'),before:[{...a,callSha256:h('0')}],after:[],observation:'before_only'},
  {before:[a],after:[b],observation:'both',serviceSha256,changed:['buildIdentity'],bindingsChanged:true}]};
const inventories = {before:[{sourceSha256:h('d'),knownAt:1}],after:[{sourceSha256:h('e'),knownAt:8}]};
const row = (ns,change,x,y) => ({namespaceSha256:h(ns),nameSha256:h('f'),change,
  beforeVersionsSha256:x.map(h),afterVersionsSha256:y.map(h)});
const components = [row('1','added',[],['1']),row('2','removed',['2'],[]),
  row('3','version_changed',['1','2'],['2','3']),row('4','unchanged',['4'],['4'])];
const show = patch => dependencyComparison(follow,delta,{...common,execution:'unknown',serviceSha256,
  beforeCall:a,afterCall:b,inventories,components,...patch}).groups[1].inventory;
assert.deepEqual(show().rows.map(r=>r.title.split(' ')[0]),['추가','제거','버전','유지']);
for (const ref of ['d','e']) assert.ok(show().sources.some(line=>line.includes(h(ref))));
assert.deepEqual(show({status:'empty',components:[]}).rows,[]);
for (const patch of [{knownAt:9},{selectedPeerFailure:last},{selectedRecurrence:first},{serviceSha256:h('e')},
  {afterCall:{...b,callSourceSha256:h('3')}},{beforeCall:b},{status:'restricted'},{execution:'confirmed'},
  {inventories:{...inventories,before:[]}},{inventories:{...inventories,after:[{knownAt:9,sourceSha256:h('f')}]}},
  {components:[components[0],components[0]]},{components:[row('1','removed',[],['1'])]},
  {components:[row('3','version_changed',['1'],['2','2'])]},{components:[row('1','added',[],[])]}])
  assert.throws(()=>show(patch));
for (const [reason,label,status='partial'] of [['inventory_gap','공백'],['missing_inventory','누락'],
  ['late_inventory','지연'],['conflicting_inventory','상충','conflict'],['unverified_dependency_pair','불일치','unknown']])
  assert.ok(dependencyComparison(follow,delta,{origin:'synthetic',status,reason}).notice.includes(label));
