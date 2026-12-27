(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./graph-view.js'));
  else factory(root.JjamGraphView).mount(document);
})(globalThis, function (graphView) {
  'use strict';
  const MAX_BYTES = 10 * 1024 * 1024, MAX_APPROVAL = 65536, MAX_SPANS = 100;
  const buildFields = ['repository', 'revision', 'build', 'module', 'artifactSha256'];
  const digest = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
  const text = value => typeof value === 'string' && value.trim() === value && value.length > 0;
  const validId = (value, size) => text(value) && value.length === size &&
    /^[a-f0-9]+$/.test(value) && !/^0+$/.test(value);
  const build = b => b && buildFields.every(k => text(b[k])) && digest(b.artifactSha256);
  const matches = (a, b) => buildFields.every(k => a[k] === b[k]);
  const unknown = () => ({status: 'UNKNOWN'});
  const mismatch = () => ({status: 'MISMATCH'});
  const denied = () => ({status: 'DENIED'});
  const partial = reason => ({status: 'PARTIAL', reasons: [reason]});

  function parse(bytes) {
    const raw = new TextDecoder('utf-8', {fatal: true}).decode(bytes);
    const result = JSON.parse(raw);
    // JSON.parse accepts repeated keys. Reject ambiguity, including escaped keys.
    const stack = [];
    for (const [token] of raw.matchAll(/"(?:[^"\\]|\\.)*"\s*:?|[{}\[\]]/g)) {
      if (token === '{' || token === '[') stack.push(new Set());
      else if (token === '}' || token === ']') stack.pop();
      else if (token.endsWith(':')) {
        const key = JSON.parse(token.slice(0, -1));
        const keys = stack[stack.length - 1];
        if (keys.has(key)) throw new TypeError('Duplicate key');
        keys.add(key);
      }
      if (stack.length > 48) throw new TypeError('Depth limit');
    }
    return result;
  }

  async function sha(bytes) {
    const hash = await crypto.subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('');
  }

  function authorize(a) {
    if (!a || a.read === undefined || !text(a.tenant) || !text(a.traceTenant)) return unknown();
    if (a.read !== true || a.tenant !== a.traceTenant) return denied();
    if (!text(a.analysisRunId) || !text(a.analyzer) || !build(a.buildIdentity) ||
        !validId(a.traceId, 32) || ![a.indexSha256, a.graphSha256, a.traceSha256,
          a.analysisConfigSha256, a.telemetryConfigSha256].every(digest)) return unknown();
    if (!['wala', 'javaparser'].includes(a.analyzer)) return {status: 'UNSUPPORTED'};
  }

  function validate(a, g, t) {
    const req = g?.request, ref = req?.ref;
    if (!Array.isArray(t?.spans) && (t?.stage || t?.flows || t?.flow || t?.summary ||
        t?.aggregates || /flow/i.test(t?.schema))) return {status: 'UNSUPPORTED'};
    if (!ref || !text(ref.tenant) || !text(ref.run_id) || !digest(ref.index_sha256) ||
        !text(req.analyzer) || !text(t.analysisRunId) || !digest(t.indexSha256) ||
        !validId(t.traceId, 32) || !digest(t.analysisConfigSha256) || !build(t.buildIdentity)) return unknown();
    if (ref.tenant !== a.tenant || (Object.hasOwn(t, 'tenant') && t.tenant !== a.tenant)) return denied();
    if (ref.run_id !== a.analysisRunId || t.analysisRunId !== a.analysisRunId ||
        ref.index_sha256 !== a.indexSha256 || t.indexSha256 !== a.indexSha256 ||
        req.analyzer !== a.analyzer || t.traceId !== a.traceId ||
        t.analysisConfigSha256 !== a.analysisConfigSha256 || !matches(t.buildIdentity, a.buildIdentity) ||
        t.status === 'MISMATCH') return mismatch();
    if (!['PARTIAL','STATIC_CANDIDATES','UNRESOLVED'].includes(g.status) ||
        !['PARTIAL','OBSERVED','UNRESOLVED'].includes(t.status) ||
        ![g.methods,g.calls,g.reasons,t.spans,t.edges,t.collectionReasons,t.rejected].every(Array.isArray) ||
        !Array.isArray(req.root) || ![req.max_nodes, req.max_edges, req.max_depth].every(n =>
          Number.isSafeInteger(n) && n > 0)) return unknown();
    if (g.methods.length > Math.min(req.max_nodes, graphView.DEFAULT_MAX_NODES) ||
        g.calls.length > Math.min(req.max_edges, graphView.DEFAULT_MAX_EDGES)) return partial('GRAPH_LIMIT');
    if (t.spans.length > MAX_SPANS || t.edges.length > MAX_SPANS) return partial('TRACE_LIMIT');
    const allowedKinds = a.analyzer === 'wala' ? ['possible-call'] :
      ['declared-call', 'declared-constructor-call'];
    if (!g.methods.every(m => Array.isArray(m) && m[0] === a.buildIdentity.module) ||
        !g.calls.every(c => allowedKinds.includes(c.kind))) return mismatch();
    for (const span of t.spans) {
      if (!build(span.resource) || !digest(span.resource.configSha256) ||
          !validId(span.traceId, 32) || !validId(span.spanId, 16)) return unknown();
      if (!matches(span.resource, a.buildIdentity) || span.traceId !== a.traceId ||
          span.resource.configSha256 !== a.telemetryConfigSha256) return mismatch();
    }
    if (g.status === 'UNRESOLVED' || t.status === 'UNRESOLVED') {
      const causes = new Set();
      if (g.status === 'UNRESOLVED') {
        if (g.methods.length || g.calls.length) return unknown();
        collectReasons(causes, g.reasons, graphReasons);
      }
      if (t.status === 'UNRESOLVED') {
        if (t.spans.length || t.edges.length) return unknown();
        collectReasons(causes, t.collectionReasons, traceReasons);
      }
      return causes.size ? {status:'UNKNOWN', reasons:[...causes]} : unknown();
    }
  }

  function resolve(span, keys, ambiguous) {
    const candidates = span.symbolCandidates;
    if (span.symbolStatus !== 'unique-name-resolved' || !Array.isArray(candidates) ||
        candidates.length !== 1) return null;
    const c = candidates[0];
    if (c.module !== span.resource.module || c.class !== span.class || c.name !== span.method) return null;
    const key = graphView.symbolKey(c);
    return keys.has(key) && !ambiguous.has(key) ? key : null;
  }

  function compare(a, g, t) {
    const failure = validate(a, g, t);
    if (failure) return failure;
    const projection = graphView.projectCalls(g);
    const keys = new Set(projection.methods.map(m => m.id));
    // A unique-name claim cannot override conflicting descriptors in this same index.
    const byName = new Map(), ambiguous = new Set();
    function register(symbol) {
      const key = graphView.symbolKey(symbol);
      const name = JSON.stringify(JSON.parse(key).slice(0, 3));
      if (byName.has(name) && byName.get(name) !== key) {
        ambiguous.add(key);
        ambiguous.add(byName.get(name));
      } else byName.set(name, key);
    }
    g.methods.forEach(register);
    for (const span of t.spans) {
      if (Array.isArray(span.symbolCandidates)) span.symbolCandidates.forEach(register);
    }
    const pairs = new Map(), spans = new Map(), parents = new Map(), observed = [];
    const gaps = new Set();
    if (g.status === 'PARTIAL' || g.reasons.length) {
      collectReasons(gaps, g.reasons, graphReasons, 'GRAPH_PARTIAL');
    }
    if (t.status === 'PARTIAL' || t.collectionReasons.length || t.rejected.length) {
      collectReasons(gaps, t.collectionReasons, traceReasons, 'TRACE_PARTIAL');
    }
    for (const edge of projection.edges) {
      const id = JSON.stringify([edge.source, edge.target]);
      if (!pairs.has(id)) pairs.set(id, {source: edge.source, target: edge.target, calls: [], seen: []});
      pairs.get(id).calls.push(edge.ordinal);
    }
    for (const s of t.spans) {
      if (spans.has(s.spanId) || !Object.hasOwn(s, 'parentSpanId') ||
          (s.parentSpanId !== null && !validId(s.parentSpanId, 16))) return unknown();
      spans.set(s.spanId, {parent: s.parentSpanId, key: resolve(s, keys, ambiguous)});
    }
    for (const e of t.edges) {
      const child = spans.get(e.childSpanId), parent = spans.get(e.parentSpanId);
      if (!child || !child.parent || parents.has(e.childSpanId) || child.parent !== e.parentSpanId ||
          e.relation !== 'observed-span-parent' ||
          e.parentState !== (parent ? 'collected' : 'external-or-not-collected')) return unknown();
      parents.set(e.childSpanId, e.parentSpanId);
      if (!parent) { gaps.add('PARENT_EXTERNAL_OR_NOT_COLLECTED'); continue; }
      const pair = pairs.get(JSON.stringify([parent.key, child.key]));
      const row = {parent: e.parentSpanId, child: e.childSpanId, source: parent.key, target: child.key};
      if (!parent.key || !child.key) gaps.add('TRACE_SYMBOL');
      if (pair) pair.seen.push(row);
      observed.push(row);
    }
    for (const [id, span] of spans) {
      if (span.parent && !parents.has(id)) return unknown();
      const path = new Set();
      for (let p = id; parents.has(p); p = parents.get(p)) {
        if (path.has(p)) return unknown();
        path.add(p);
      }
    }
    if (!spans.size) return unknown();
    const all = [...pairs.values()];
    return {status: gaps.size ? 'PARTIAL' : 'AVAILABLE', reasons: [...gaps],
      graphStatus: g.status, traceStatus: t.status, analyzer: a.analyzer, pairs: all, observed,
      both: all.filter(pair => pair.seen.length)};
  }

  async function read(files) {
    const [approval, graph, trace] = files;
    if (!approval) return unknown();
    if (approval.size > MAX_APPROVAL) return partial('APPROVAL_LIMIT');
    let a, approvalBytes;
    try { approvalBytes = await approval.arrayBuffer(); }
    catch { return {status:'ERROR'}; }
    try { a = parse(approvalBytes); }
    catch { return unknown(); }
    const failure = authorize(a);
    if (failure) return failure;
    if (!graph || !trace) return unknown();
    if (graph.size > MAX_BYTES) return partial('GRAPH_BYTES');
    if (trace.size > MAX_BYTES) return partial('TRACE_BYTES');
    let left, right;
    try { [left, right] = await Promise.all([graph.arrayBuffer(), trace.arrayBuffer()]); }
    catch { return {status:'ERROR'}; }
    if (await sha(left) !== a.graphSha256 || await sha(right) !== a.traceSha256) return mismatch();
    try { return compare(a, parse(left), parse(right)); }
    catch { return unknown(); }
  }

  const messages = {
    UNKNOWN: '미확인 · 승인 정보나 부모 관계가 누락됐거나 입력 형식을 확인할 수 없습니다.',
    DENIED: '읽기 거절 · 현재 조직의 읽기 승인을 확인하세요.',
    ERROR: '읽기 실패 · 파일에 접근할 수 없습니다. 다시 선택하세요.',
    MISMATCH: '대조 거절 · 파일 지문, 빌드, 분석 또는 요청 선택이 승인과 다릅니다.',
    UNSUPPORTED: '미지원 · 단일 요청과 지원되는 분석기의 정적 그래프가 필요합니다.',
    AVAILABLE: '대조 완료',
    PARTIAL: '부분 결과 (PARTIAL)'
  };
  // Translate only producer-defined codes. Never echo diagnostic text from a file.
  function collectReasons(gaps, codes, table, fallback) {
    if (!codes.length && fallback) gaps.add(fallback);
    for (const code of codes) {
      if (typeof code === 'string' && Object.hasOwn(table, code)) gaps.add(code);
      else if (fallback) gaps.add(fallback);
    }
  }
  const graphReasons = {
    HISTORY_NOT_COLLECTED: '정적 그래프의 분석 이력을 수집하지 못했습니다.',
    ROOT_NOT_IN_ANALYZER: '정적 분석에서 시작 메서드를 찾지 못했습니다.',
    TIME_BUDGET: '정적 그래프 조회가 시간 상한에 닿았습니다.',
    GRAPH_INCOMPLETE: '정적 그래프에서 일부 연결을 확인할 수 없습니다.',
    DIAGNOSTICS_NOT_COLLECTED: '정적 분석의 진단 정보를 수집하지 못했습니다.',
    DIAGNOSTIC_COUNT_MISMATCH: '정적 분석의 진단 건수가 원본과 다릅니다.',
    ANALYZER_UNRESOLVED: '정적 분석에서 일부 호출 대상을 확인하지 못했습니다.',
    ANALYZER_EXCLUDED: '정적 분석에서 일부 항목을 제외했습니다.',
    DANGLING_STATIC_CALLS: '정적 그래프에 연결되지 않은 호출이 있습니다.',
    DEPTH_LIMIT: '정적 그래프가 탐색 깊이 상한에 닿았습니다.',
    EDGE_LIMIT: '정적 그래프가 호출 수 상한에 닿았습니다.',
    NODE_LIMIT: '정적 그래프가 메서드 수 상한에 닿았습니다.'
  };
  const traceReasons = {
    NO_MATCHING_SPANS: '요청 기록에서 조건에 맞는 구간을 찾지 못했습니다.',
    MISSING_BUILD_IDENTITY: '요청 기록에서 빌드 정보가 없는 구간을 제외했습니다.',
    BUILD_IDENTITY_MISMATCH: '요청 기록에서 빌드가 다른 구간을 제외했습니다.',
    TELEMETRY_CONFIG_MISMATCH: '요청 기록에서 계측 설정이 일치하지 않는 구간을 제외했습니다.',
    PER_TRACE_RECORD_LIMIT: '요청 기록이 수집 구간 수 상한에 닿았습니다.',
    OUTPUT_BYTE_LIMIT: '요청 기록이 수집 용량 상한에 닿았습니다.',
    PARENT_EXTERNAL_OR_NOT_COLLECTED: '요청 기록에서 부모 구간이 수집 범위 밖에 있습니다.',
    INVALID_SPAN_ID: '요청 기록에서 잘못된 구간 식별자를 제외했습니다.',
    DUPLICATE_RESOURCE_ATTRIBUTE: '요청 기록에 중복된 자원 속성이 있습니다.',
    DUPLICATE_SPAN_ATTRIBUTE: '요청 기록에 중복된 구간 속성이 있습니다.'
  };
  const reasons = {
    ...graphReasons, ...traceReasons,
    GRAPH_PARTIAL: '정적 그래프가 일부만 수집됐습니다.',
    TRACE_PARTIAL: '요청 기록에 수집 공백이 있습니다.',
    TRACE_SYMBOL: '요청 기록에 오버로드 등으로 메서드 대응이 미확인인 구간이 있습니다.',
    GRAPH_LIMIT: '정적 그래프가 메서드 또는 호출 조회 상한을 넘었습니다.',
    TRACE_LIMIT: '요청 기록이 구간 상한을 넘었습니다.',
    APPROVAL_LIMIT: '승인 파일이 입력 상한을 넘었습니다.',
    GRAPH_BYTES: '정적 그래프가 파일 크기 상한을 넘었습니다.',
    TRACE_BYTES: '요청 기록이 파일 크기 상한을 넘었습니다.'
  };

  function mount(doc) {
    const byId = id => doc.getElementById(id);
    const inputs = ['approval', 'graph', 'trace'].map(byId);
    const status = byId('status'), results = byId('results');
    let generation = 0;
    function clear() {
      generation++;
      results.replaceChildren();
      status.dataset.state = 'READY';
      status.textContent = '파일 세 개를 선택한 뒤 관계 대조를 실행하세요.';
    }
    function resetInputs() {
      for (const input of inputs) {
        input.value = '';
        input.parentElement.classList.remove('selected');
        input.nextElementSibling.textContent = '파일 선택';
      }
    }
    function append(parent, tag, content) {
      const node = doc.createElement(tag);
      node.textContent = content;
      parent.append(node);
      return node;
    }
    function method(id, full = false) {
      if (!id) return '메서드 미확인';
      const [module, type, name, descriptor] = JSON.parse(id);
      const label = type.split('.').pop() + '.' + name;
      if (!/^[\p{L}\p{N}_$.<>]+$/u.test(label)) return '메서드명 표시 제한';
      if (!full) return label;
      // Never render repository, source paths, raw evidence or arbitrary diagnostics.
      if (!/^[\w.\p{L}$-]+$/u.test(module) || !/^[\w.\p{L}$]+$/u.test(type) ||
          !/^\([\w\p{L}$;/[.]*\)[\w\p{L}$;/[.]+$/u.test(descriptor)) return label;
      return module + ' · ' + type + '.' + name + descriptor.replaceAll('/', '.');
    }
    function render(result) {
      const legend = append(results, 'div', '');
      legend.id = 'legend';
      for (const [id, title, count] of [
        ['staticCount', '정적 후보 쌍', result.pairs.length],
        ['observedCount', '관측한 부모·자식 관계', result.observed.length],
        ['bothCount', '두 근거가 있는 쌍', result.both.length]
      ]) {
        const box = append(legend, 'div', title);
        box.className = 'metric';
        append(box, 'strong', String(count)).id = id;
      }
      const analyzer = result.analyzer === 'wala' ? 'WALA' : 'JavaParser';
      append(results, 'p', analyzer + ' · ' + result.graphStatus + '　/　Trace · ' + result.traceStatus).className = 'source';
      append(results, 'p', '정적 후보는 코드에서 찾은 가능성입니다. 관측한 부모·자식 관계만으로 동기 호출이나 HTTP 경로를 확정할 수 없습니다.');
      function section(title, kind, rows) {
        append(results, 'h2', title);
        if (!rows.length) append(results, 'p', '대응하는 관계가 없습니다.');
        for (const row of rows) {
          const detail = append(results, 'details', '');
          detail.dataset.kind = kind;
          const label = method(row.source) + ' → ' + method(row.target);
          append(detail, 'summary', label);
          append(detail, 'p', method(row.source, true) + ' → ' + method(row.target, true));
          if (row.calls) append(detail, 'p', '정적 후보 · ' + analyzer + ' 그래프의 호출 항목 ' + row.calls.join(', '));
          for (const item of row.seen || [row]) {
            append(detail, 'p', '직접 관측 · 부모 구간 ' + item.parent + ' → 자식 구간 ' + item.child);
          }
        }
      }
      section('두 근거가 있는 관계', 'both', result.both);
      section('관측한 부모·자식 관계', 'observed', result.observed);
      section('전체 정적 후보', 'static', result.pairs);
    }
    for (const input of inputs) {
      input.addEventListener('change', () => {
        clear();
        const selected = input.files.length === 1;
        input.parentElement.classList.toggle('selected', selected);
        input.nextElementSibling.textContent = selected ? '선택 완료' : '파일 선택';
      });
      input.addEventListener('cancel', clear);
    }
    byId('compare').addEventListener('click', async () => {
      clear();
      const current = generation;
      const files = inputs.map(input => input.files[0]);
      resetInputs();
      status.textContent = '승인과 파일 지문을 확인하고 있습니다.';
      let result;
      try { result = await read(files); } catch { result = {status:'ERROR'}; }
      if (current !== generation) return;
      if (result.pairs) render(result);
      const title = result.status === 'UNKNOWN' && result.reasons ? '미확인 ·' : messages[result.status];
      status.textContent = [title, ...(result.reasons || []).map(k => reasons[k])].join(' ');
      status.dataset.state = result.status;
      status.focus();
    });
    doc.defaultView.addEventListener('pagehide', () => { clear(); resetInputs(); });
  }

  return {read, mount, MAX_BYTES, MAX_SPANS};
});
