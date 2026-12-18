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
const inventory = {...common,execution:'unknown',serviceSha256,beforeCall:a,afterCall:b,inventories,components};
const target = v => ({namespaceSha256:h('3'),nameSha256:h('f'),versionSha256:h(v)});
const side = (call,refs,v) => ({call,inventories:refs,cycleDetected:true,
  declarations:[{sourceSha256:h('7'),knownAt:8}],paths:[
    {kind:'direct',nodes:[target('2')]},
    {kind:'transitive',nodes:[{...target('0'),namespaceSha256:h('6')},target(v)]}]});
const before = side(a,inventories.before,'1'), after = side(b,inventories.after,'3');
const page = {...common,execution:'unknown',serviceSha256,selectedComponent:components[2],before,after};
const show = paths => dependencyComparison(follow,delta,inventory,paths);
const rows = show(page).groups[1].inventory.rows;
assert.equal(rows.filter(r=>r.paths).length,1);
for (const build of rows[2].paths) {
  assert.ok(build.lines.some(line=>line.includes('순환')));
  assert.ok(build.lines.some(line=>line.includes(h('7'))));
  assert.deepEqual(build.routes.map(r=>r.steps.length),[1,2]);
}
for (const patch of [{knownAt:9},{serviceSha256:h('a')},{selectedPeerFailure:last},{selectedRecurrence:first},
  {selectedComponent:components[0]},{status:'restricted'},{before:{...before,call:b}},
  {after:{...after,paths:before.paths}},{before:{...before,inventories:inventories.after}},
  {after:{...after,declarations:[{knownAt:10,sourceSha256:h('1')}]}},
  {before:{...before,paths:[]}},{after:{...after,paths:[...after.paths,after.paths[0]]}}])
  assert.throws(()=>show({...page,...patch}));
for (const [reason,label,status='partial'] of [['path_limit','한도'],['missing_declarations','누락'],
  ['conflicting_declarations','상충','conflict'],['unverified_component','불일치','unknown']])
  assert.ok(show({origin:'synthetic',status,reason}).notice.includes(label));
assert.ok(dependencyComparison(follow,delta,{...inventory,components:[],status:'empty'},
  {origin:'synthetic',status:'unknown',reason:'unverified_component'}).notice.includes('0건'));
