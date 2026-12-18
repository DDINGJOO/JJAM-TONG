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
const pair = (root,end,kind='transitive') => ({
  rootVersionSha256:h(root),reachedVersionSha256:h(end),kind,pathCount:1});
const direct = pair('2','2','direct');
const metadata = ({paths,...rest}) => rest;
const result = {...page,before:metadata(before),after:metadata(after),roots:[
  {...target('2'),observation:'both',changed:false,before:[direct],after:[direct]},
  {namespaceSha256:h('6'),nameSha256:h('f'),observation:'both',changed:true,
    before:[pair('0','1')],after:[pair('0','3')]}
]};
delete result.roots[0].versionSha256;
const show = (r,p=page) => dependencyComparison(follow,delta,inventory,p,r);
const roots = show(result).groups[1].inventory.rows[2].roots;
assert.equal(roots.length,2);
assert.match(roots[0].title,/동일/);
assert.match(roots[1].title,/변경/);
for (const build of roots[1].builds) {
  assert.equal(build.pairs.length,1);
  assert.equal(build.pairs[0].routes[0].steps.length,2);
  assert.ok(build.lines.some(line=>line.includes(h('7'))));
  assert.ok(build.lines.some(line=>line.includes('순환')));
}
const moved = JSON.parse(JSON.stringify(page));
moved.after.paths[1].nodes[0].namespaceSha256=h('8');
const old = result.roots[1];
const split = {...result,roots:[result.roots[0],
  {namespaceSha256:h('6'),nameSha256:h('f'),observation:'before_only',before:old.before,after:[]},
  {namespaceSha256:h('8'),nameSha256:h('f'),observation:'after_only',before:[],after:old.after}]};
assert.match(show(split,moved).groups[1].inventory.rows[2].roots[2].title,/재실패에서만/);
for (const patch of [{knownAt:9},{serviceSha256:h('a')},{selectedPeerFailure:last},{selectedRecurrence:first},
  {selectedComponent:components[0]},{status:'restricted'},{before:{...result.before,call:b}},
  {roots:[]},{roots:[result.roots[0],{...old,after:[{...old.after[0],pathCount:2}]}]},
  {after:{...result.after,declarations:[]}}]) assert.throws(()=>show({...result,...patch}));
for (const [reason,label,status='partial'] of [['missing_declarations','누락'],['late_declarations','지연'],
  ['conflicting_declarations','상충','conflict'],['unverified_paths','불일치','unknown']])
  assert.ok(show({origin:'synthetic',status,reason}).notice.includes(label));
