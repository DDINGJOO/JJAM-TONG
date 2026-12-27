(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.JjamGraphView = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const WITNESS_NOT_ALL_PATHS = 'WITNESS_NOT_ALL_PATHS';
  const DEFAULT_MAX_NODES = 200;
  const DEFAULT_MAX_EDGES = 600;
  const DEFAULT_MAX_BRIDGES = 200;
  const DEFAULT_MAX_DEPTH = 12;
  const DEFAULT_MAX_WORK = 6000;

  function compareText(left, right) { const a = String(left), b = String(right); return a < b ? -1 : a > b ? 1 : 0; }
  function boundedOption(value, fallback, maximum) { return Number.isFinite(value) ? Math.min(maximum, Math.max(0, Math.floor(value))) : fallback; }
  function canonicalValue(value, seen) {
    if (value === null || typeof value !== 'object') return JSON.stringify(value);
    if (seen.has(value)) return '"[Circular]"';
    seen.add(value);
    const result = Array.isArray(value) ? '[' + value.map(item => canonicalValue(item, seen)).join(',') + ']' : '{' + Object.keys(value).sort(compareText).map(key => JSON.stringify(key) + ':' + canonicalValue(value[key], seen)).join(',') + '}';
    seen.delete(value); return result;
  }
  // There is no required evidence ID, so this canonical actual-evidence order is
  // independent of object-key and edge-array serialization order. Exact ties may
  // retain input order because their observable evidence is identical.
  function edgeOrder(left, right) { return compareText(left.source, right.source) || compareText(left.target, right.target) || compareText(left.evidenceOrder, right.evidenceOrder) || left.index - right.index; }
  function candidateOrder(left, right) { return compareText(left.source, right.source) || compareText(left.target, right.target); }
  function addReason(reasons, code) { if (!reasons.includes(code)) reasons.push(code); }
  function materializeWitness(source, current, finalEdge) {
    const records = []; for (let record = current; record; record = record.parent) records.push(record); records.reverse();
    return { semantics: WITNESS_NOT_ALL_PATHS, methodIds: [source].concat(records.map(record => record.id), finalEdge.target), edges: records.map(record => record.via.edge).concat(finalEdge.edge) };
  }

  function projectGraph(data, options) {
    const graph = data || {}, settings = options || {}, includePrivate = settings.includePrivate === true;
    const maxNodes = boundedOption(settings.maxNodes, DEFAULT_MAX_NODES, DEFAULT_MAX_NODES), maxEdges = boundedOption(settings.maxEdges, DEFAULT_MAX_EDGES, DEFAULT_MAX_EDGES), maxBridges = boundedOption(settings.maxBridges, DEFAULT_MAX_BRIDGES, DEFAULT_MAX_BRIDGES), maxDepth = boundedOption(settings.maxDepth, DEFAULT_MAX_DEPTH, DEFAULT_MAX_DEPTH), maxWork = boundedOption(settings.maxWork, DEFAULT_MAX_WORK, DEFAULT_MAX_WORK);
    const allMethods = Array.isArray(graph.methods) ? graph.methods : [], allEdges = Array.isArray(graph.edges) ? graph.edges : [], rootId = graph.rootId, projectionReasons = [], methodsById = new Map();
    if (allMethods.length > maxNodes) addReason(projectionReasons, 'INPUT_NODE_LIMIT');
    if (allEdges.length > maxEdges) addReason(projectionReasons, 'INPUT_EDGE_LIMIT');
    for (const method of allMethods.slice(0, maxNodes)) if (method && method.id !== undefined && method.id !== null && !methodsById.has(method.id)) methodsById.set(method.id, method);
    const visibleIds = new Set(), hiddenIds = new Set();
    for (const [id, method] of methodsById) { if (includePrivate || id === rootId || method.visibility !== 'private') visibleIds.add(id); else hiddenIds.add(id); }
    const methods = [...methodsById.entries()].filter(([id]) => visibleIds.has(id)).sort(([left], [right]) => compareText(left, right)).map(([, method]) => method);
    const indexedEdges = allEdges.slice(0, maxEdges).map((edge, index) => ({ edge, index, source: edge && edge.source, target: edge && edge.target })).filter(({ edge, source, target }) => edge && source !== undefined && source !== null && target !== undefined && target !== null).map(entry => ({ ...entry, evidenceOrder: canonicalValue(entry.edge, new Set()) }));
    const direct = indexedEdges.filter(({ source, target }) => visibleIds.has(source) && visibleIds.has(target));
    const edges = direct.slice().sort(edgeOrder).map(({ edge }) => edge), hiddenEdges = Math.max(0, allEdges.length - direct.length);
    if (includePrivate) return { methods: [...methodsById.values()], edges: direct.map(({ edge }) => edge), collapsedEdges: [], hiddenNodes: 0, hiddenEdges: 0, collapsedTruncated: projectionReasons.length > 0, projectionReasons };

    const outgoing = new Map();
    for (const entry of indexedEdges) { if (!outgoing.has(entry.source)) outgoing.set(entry.source, []); outgoing.get(entry.source).push(entry); }
    for (const list of outgoing.values()) list.sort(edgeOrder);
    const candidates = []; let work = 0, traversalStopped = false;
    function keepCandidate(source, target, current, finalEdge) {
      const candidate = { source, target, type: 'HIDDEN_PRIVATE_PATH' }, capacity = maxBridges + 1, insertAt = candidates.findIndex(item => candidateOrder(candidate, item) < 0);
      if (capacity === 0 || (candidates.length >= capacity && insertAt === -1)) { addReason(projectionReasons, 'BRIDGE_LIMIT'); return; }
      candidate.witness = materializeWitness(source, current, finalEdge);
      if (insertAt === -1) candidates.push(candidate); else candidates.splice(insertAt, 0, candidate);
      if (candidates.length > capacity) candidates.pop();
      if (candidates.length > maxBridges) addReason(projectionReasons, 'BRIDGE_LIMIT');
    }
    for (const source of [...visibleIds].sort(compareText)) {
      if (traversalStopped) break;
      const starts = (outgoing.get(source) || []).filter(({ target }) => hiddenIds.has(target)); if (!starts.length) continue;
      if (maxDepth === 0) { addReason(projectionReasons, 'TRAVERSAL_DEPTH_LIMIT'); continue; }
      const queue = [], visited = new Set(), targets = new Set();
      for (const entry of starts) if (!visited.has(entry.target)) { visited.add(entry.target); queue.push({ id: entry.target, parent: null, via: entry, depth: 1 }); }
      for (let cursor = 0; cursor < queue.length && !traversalStopped; cursor += 1) {
        const current = queue[cursor];
        for (const next of outgoing.get(current.id) || []) {
          if (work >= maxWork) { addReason(projectionReasons, 'TRAVERSAL_WORK_LIMIT'); traversalStopped = true; break; }
          work += 1;
          if (visibleIds.has(next.target)) { if (!targets.has(next.target)) { targets.add(next.target); keepCandidate(source, next.target, current, next); } }
          else if (hiddenIds.has(next.target) && !visited.has(next.target)) { if (current.depth >= maxDepth) addReason(projectionReasons, 'TRAVERSAL_DEPTH_LIMIT'); else { visited.add(next.target); queue.push({ id: next.target, parent: current, via: next, depth: current.depth + 1 }); } }
        }
      }
    }
    candidates.sort(candidateOrder);
    return { methods, edges, collapsedEdges: candidates.slice(0, maxBridges), hiddenNodes: hiddenIds.size, hiddenEdges, collapsedTruncated: projectionReasons.length > 0, projectionReasons };
  }
  // A direct GraphResult uses tuple identities, not the display names in the workbench.
  function symbolKey(symbol) {
    const tuple = Array.isArray(symbol) ? symbol :
      [symbol.module, symbol.class, symbol.name, symbol.descriptor];
    if (tuple.length !== 4 || !tuple.every(value =>
      typeof value === 'string' && value.trim() && value.length <= 2048)) {
      throw new TypeError('Invalid graph symbol');
    }
    return JSON.stringify(tuple);
  }

  function projectCalls(graph) {
    const methods = graph.methods.map(tuple => ({id: symbolKey(tuple)}));
    const ids = new Set(methods.map(method => method.id));
    if (ids.size !== methods.length || !ids.has(symbolKey(graph.request.root))) {
      throw new TypeError('Invalid graph inventory');
    }
    const edges = graph.calls.map((call, index) => {
      const source = symbolKey(call.caller), target = symbolKey(call.target);
      if (!ids.has(source) || !ids.has(target)) throw new TypeError('Dangling call');
      return {source, target, ordinal: index + 1};
    });
    // Private-method bridges must never become evidence of a direct call.
    return projectGraph({methods, edges}, {includePrivate: true});
  }

  return { projectGraph, projectCalls, symbolKey, WITNESS_NOT_ALL_PATHS, DEFAULT_MAX_NODES, DEFAULT_MAX_EDGES, DEFAULT_MAX_BRIDGES, DEFAULT_MAX_DEPTH, DEFAULT_MAX_WORK };
});
