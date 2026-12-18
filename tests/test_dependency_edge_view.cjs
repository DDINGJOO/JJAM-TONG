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
const {roots,...base} = result;
const edge = (side,count) => {
  const [parent,child] = page[side].paths[1].nodes;
  return {parent,child,before:count,after:1-count,observation:side+'_only'};
};
const selected = {...base,selectedRoot:roots[1],edges:[edge('before',1),edge('after',0)]};
const show = value => dependencyComparison(follow,delta,inventory,page,result,value);
const view = value => show(value).groups[1].inventory.rows[2].edges;
const linked = view(selected);
assert.equal(linked.root,2);
assert.deepEqual(linked.rows.map(r=>[r.before.length,r.after.length]),[[1,0],[0,1]]);
assert.ok(linked.rows[1].after[0].steps[1].includes(h('3')));
assert.ok(linked.sides[1].lines.some(line=>line.includes(h('7'))));
assert.deepEqual(view({...base,selectedRoot:roots[0],edges:[]}).rows,[]);
const [firstEdge,secondEdge] = selected.edges;
for (const patch of [{knownAt:9},{serviceSha256:h('a')},{selectedPeerFailure:last},{selectedRecurrence:first},
  {selectedRoot:roots[0]},{status:'restricted'},{before:{...base.before,call:b}},
  {edges:[]},{edges:[{...firstEdge,before:2},secondEdge]},
  {edges:[{...firstEdge,parent:firstEdge.child,child:firstEdge.parent},secondEdge]},
  {after:{...base.after,declarations:[]}}]) assert.throws(()=>show({...selected,...patch}));
for (const [reason,label,status='partial'] of [['missing_declarations','누락'],['late_declarations','지연'],
  ['conflicting_declarations','상충','conflict'],['unverified_roots','불일치','unknown']])
  assert.ok(show({origin:'synthetic',status,reason}).notice.includes(label));
