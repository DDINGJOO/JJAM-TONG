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
const version = ({nodes,kind},through) => ({
  reachedVersionSha256:nodes[nodes.length-1].versionSha256,through,bypass:1-through,
  remainingDeclaredPath:!through,roots:[{root:nodes[0],kind,through,bypass:1-through}]
});
const impact = {...base,selectedRoot:roots[1],selectedEdge:selected.edges[0],runtimeImpact:'unknown',
  before:{...base.before,versions:[version(before.paths[1],1),version(before.paths[0],0)]},
  after:{...base.after,versions:[version(after.paths[0],0),version(after.paths[1],0)]}};
const show = value => dependencyComparison(follow,delta,inventory,page,result,selected,value);
const [analyzed,other] = show(impact).groups[1].inventory.rows[2].edges.rows;
assert.equal(other.bypasses,null);
assert.deepEqual(analyzed.bypasses.map(rows=>rows.map(r=>[r.through,r.routes.length])),[[[1,0],[0,1]],[[0,1],[0,1]]]);
assert.ok(analyzed.bypasses[1][1].routes[0].steps[1].endsWith(h('3')));
assert.equal(analyzed.bypasses[0][1].routes[0].steps.length,1);
for (const change of [
  r=>r.before.versions[0].bypass++,
  r=>r.after.versions[1].roots[0].root.versionSha256=h('5'),
  r=>r.before.call.buildIdentitySha256=h('f'),
  r=>r.selectedRecurrence.occurredAt++,
  r=>r.serviceSha256=h('0'),
  r=>r.selectedEdge=selected.edges[1],
  r=>r.runtimeImpact='confirmed',
  r=>r.after.declarations=[]
]) {
  const copy = JSON.parse(JSON.stringify(impact));
  change(copy);
  assert.throws(()=>show(copy));
}
assert.match(show({origin:'synthetic',status:'unknown',reason:'unverified_edges'}).notice,/불일치/);
assert.match(show({origin:'synthetic',status:'partial',reason:'missing_declarations'}).notice,/누락/);
