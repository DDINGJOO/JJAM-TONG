const assert = require('node:assert/strict');
const { performance } = require('node:perf_hooks');
const { projectGraph, WITNESS_NOT_ALL_PATHS, DEFAULT_MAX_NODES, DEFAULT_MAX_EDGES } = require('./static/graph-view.js');
const method = (id, visibility = 'public') => ({ id, visibility, className: 'Example', name: id });
const edge = (source, target, label = source + '-' + target) => ({ source, target, sites: [{ path: '/synthetic/' + label + '.java', line: 1, conditions: [{ kind: 'if', branch: 'true', expression: label }] }] });
const graph = (methods, edges, rootId = 'entry') => ({ methods, edges, rootId });
const pairs = items => items.map(item => item.source + '->' + item.target);
const reason = (result, code) => result.projectionReasons.includes(code);

function publicPrivatePublicRegression() {
  const first = edge('entry', 'privateStep'), second = edge('privateStep', 'exit');
  const result = projectGraph(graph([method('entry'), method('privateStep', 'private'), method('exit')], [first, second]));
  assert.deepEqual(result.methods.map(item => item.id), ['entry', 'exit']); assert.deepEqual(result.edges, []); assert.deepEqual(pairs(result.collapsedEdges), ['entry->exit']);
  assert.equal(result.collapsedEdges[0].type, 'HIDDEN_PRIVATE_PATH'); assert.equal(result.collapsedEdges[0].witness.semantics, WITNESS_NOT_ALL_PATHS);
  assert.deepEqual(result.collapsedEdges[0].witness.methodIds, ['entry', 'privateStep', 'exit']); assert.deepEqual(result.collapsedEdges[0].witness.edges, [first, second]); assert.deepEqual(result.projectionReasons, []);
}
function cyclesAndPrivateRootRemainCorrect() {
  const cycle = projectGraph(graph([method('entry'), method('a', 'private'), method('b', 'private'), method('exit')], [edge('entry', 'a'), edge('a', 'b'), edge('b', 'a'), edge('b', 'exit')]));
  assert.deepEqual(pairs(cycle.collapsedEdges), ['entry->exit']); assert.deepEqual(cycle.collapsedEdges[0].witness.methodIds, ['entry', 'a', 'b', 'exit']);
  const root = projectGraph(graph([method('root', 'private'), method('exit')], [edge('root', 'exit')], 'root')); assert.deepEqual(root.methods.map(item => item.id), ['exit', 'root']); assert.deepEqual(pairs(root.edges), ['root->exit']);
}
function originalReferencesAndNormalIncludePrivateArePreserved() {
  const raw = [edge('entry', 'privateStep'), edge('privateStep', 'exit')], data = graph([method('entry'), method('privateStep', 'private'), method('exit')], raw);
  const result = projectGraph(data, { includePrivate: true }); assert.deepEqual(result.edges, raw); assert.deepEqual([result.hiddenNodes, result.hiddenEdges, result.collapsedTruncated, result.projectionReasons], [0, 0, false, []]);
  (function freeze(value) { if (value && typeof value === 'object' && !Object.isFrozen(value)) { Object.freeze(value); Object.values(value).forEach(freeze); } })(data); const before = JSON.stringify(data); assert.deepEqual(projectGraph(data).collapsedEdges[0].witness.edges, raw); assert.equal(JSON.stringify(data), before);
}
function bridgeDepthAndWorkBudgetsAreHonest() {
  const data = graph([method('entry'), method('a', 'private'), method('b', 'private'), method('exit')], [edge('entry', 'a'), edge('a', 'b'), edge('b', 'a'), edge('b', 'exit')]);
  const bridges = projectGraph(graph([method('entry'), method('one', 'private'), method('two', 'private'), method('x'), method('y')], [edge('entry', 'one'), edge('one', 'x'), edge('entry', 'two'), edge('two', 'y')]), { maxBridges: 1 }); assert.equal(bridges.collapsedEdges.length, 1); assert.equal(bridges.collapsedTruncated, true); assert.ok(reason(bridges, 'BRIDGE_LIMIT'));
  const depth = projectGraph(data, { maxDepth: 1 }); assert.deepEqual(depth.collapsedEdges, []); assert.ok(reason(depth, 'TRAVERSAL_DEPTH_LIMIT'));
  const work = projectGraph(data, { maxWork: 1 }); assert.deepEqual(work.collapsedEdges, []); assert.ok(reason(work, 'TRAVERSAL_WORK_LIMIT'));
}
function duplicateEvidenceOrderingIsIndependentOfInputOrderAndFieldOrder() {
  const left = { source: 'entry', target: 'hidden', sites: [{ line: 20, path: '/synthetic/z.java', conditions: [{ expression: 'left', branch: 'true', kind: 'if' }] }] };
  const right = { sites: [{ conditions: [{ kind: 'if', branch: 'true', expression: 'right' }], path: '/synthetic/a.java', line: 10 }], target: 'hidden', source: 'entry' }, tail = edge('hidden', 'exit'), methods = [method('entry'), method('hidden', 'private'), method('exit')];
  const one = projectGraph(graph(methods, [left, right, tail])), two = projectGraph(graph(methods, [tail, right, left]));
  assert.equal(one.collapsedEdges[0].witness.edges[0].sites[0].conditions[0].expression, 'left'); assert.equal(two.collapsedEdges[0].witness.edges[0].sites[0].conditions[0].expression, 'left'); assert.strictEqual(one.collapsedEdges[0].witness.edges[0], left); assert.strictEqual(two.collapsedEdges[0].witness.edges[0], left);
}
function malformedLargeInputsAreBoundedAndHonest() {
  const count = 25000, methods = [method('entry')], edges = [edge('entry', 'private0')];
  for (let index = 0; index < count; index += 1) methods.push(method('private' + index, 'private'));
  methods.push(method('exit')); for (let index = 0; index < count - 1; index += 1) edges.push(edge('private' + index, 'private' + (index + 1))); edges.push(edge('private' + (count - 1), 'exit'));
  const started = performance.now(), result = projectGraph(graph(methods, edges)), elapsed = performance.now() - started;
  assert.ok(elapsed < 1000, 'large input projection should stay bounded, got ' + elapsed + 'ms'); assert.ok(result.methods.length <= DEFAULT_MAX_NODES); assert.ok(reason(result, 'INPUT_NODE_LIMIT')); assert.ok(reason(result, 'INPUT_EDGE_LIMIT')); assert.equal(result.collapsedTruncated, true);
}
function wideGraphStopsAtExplicitWorkBudget() {
  const methods = [method('entry'), method('exit')], edges = []; for (let index = 0; index < 198; index += 1) { const hidden = 'private' + index; methods.push(method(hidden, 'private')); edges.push(edge('entry', hidden), edge(hidden, 'exit')); }
  const started = performance.now(), result = projectGraph(graph(methods, edges), { maxWork: 10 }), elapsed = performance.now() - started;
  assert.ok(elapsed < 1000, 'wide projection should stay bounded, got ' + elapsed + 'ms'); assert.equal(result.collapsedTruncated, true); assert.ok(reason(result, 'TRAVERSAL_WORK_LIMIT')); assert.ok(result.collapsedEdges.length <= 10);
}
function originalUnsortedSequenceIsRestored() {
  const methods=[method('z'),method('a','private')], edges=[edge('z','a'),edge('a','z')];
  const result=projectGraph(graph(methods,edges,'z'),{includePrivate:true});
  assert.deepEqual(result.methods,methods);assert.deepEqual(result.edges,edges);
  assert.strictEqual(result.methods[0],methods[0]);assert.strictEqual(result.edges[0],edges[0]);
}

function directAndProjectedPathsStaySeparateAcrossInputs() {
  const direct = edge('refresh', 'notify', 'direct');
  const dispatch = edge('refresh', 'dispatch', 'dispatch');
  const resolve = edge('dispatch', 'resolve', 'resolve');
  const notify = edge('resolve', 'notify', 'via-resolve');
  const rawEdges = [notify, direct, resolve, dispatch];
  const firstInput = graph([
    method('refresh'), method('notify'), method('dispatch', 'private'), method('resolve', 'private')
  ], rawEdges, 'refresh');

  const firstView = projectGraph(firstInput);
  assert.deepEqual(firstView.edges, [direct]);
  assert.strictEqual(firstView.edges[0], direct);
  assert.deepEqual(pairs(firstView.collapsedEdges), ['refresh->notify']);
  const witness = firstView.collapsedEdges[0].witness;
  assert.deepEqual(witness.methodIds, ['refresh', 'dispatch', 'resolve', 'notify']);
  [dispatch, resolve, notify].forEach((item, index) => assert.strictEqual(witness.edges[index], item));

  const replacement = edge('refresh', 'notify', 'replacement');
  const secondInput = graph([
    method('refresh'), method('notify'), method('dispatch'), method('resolve', 'private')
  ], [replacement], 'refresh');
  const secondView = projectGraph(secondInput);
  assert.strictEqual(secondView.edges[0], replacement);
  assert.deepEqual(secondView.methods.map(item => item.id), ['dispatch', 'notify', 'refresh']);
  assert.deepEqual(secondView.collapsedEdges, []);

  const rawView = projectGraph(firstInput, { includePrivate: true });
  assert.deepEqual(rawView.edges, rawEdges);
  assert.deepEqual(rawView.collapsedEdges, []);
  assert.deepEqual(projectGraph(firstInput), firstView);
}

const tests = [originalUnsortedSequenceIsRestored,publicPrivatePublicRegression, cyclesAndPrivateRootRemainCorrect, originalReferencesAndNormalIncludePrivateArePreserved, bridgeDepthAndWorkBudgetsAreHonest, duplicateEvidenceOrderingIsIndependentOfInputOrderAndFieldOrder, malformedLargeInputsAreBoundedAndHonest, wideGraphStopsAtExplicitWorkBudget, directAndProjectedPathsStaySeparateAcrossInputs];
for (const test of tests) test();
console.log('graph-view tests passed: ' + tests.length);
