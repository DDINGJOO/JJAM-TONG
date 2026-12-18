(() => {
  'use strict';
  function sameTraceBuild(build, other) {
    return ['repository', 'revision', 'build', 'module', 'artifactSha256'].every(key =>
      typeof build?.[key] === 'string' && build[key].trim() && build[key] === other?.[key]);
  }
  function matchesTrace(data, selection) {
    const { ref, build, traceId } = selection;
    return Boolean(selection.ready && ref?.run_id && ref.index_sha256 && traceId &&
      ['OBSERVED', 'PARTIAL'].includes(data.status) && data.traceId === traceId &&
      data.analysisRunId === ref.run_id && data.indexSha256 === ref.index_sha256 &&
      sameTraceBuild(build, data.buildIdentity));
  }
  function traceNavigation(data, selection, back) {
    let origin = null;
    function clear() {
      back.remove();
      origin = null;
    }
    function move(target, from = null) {
      const valid = target?.isConnected && matchesTrace(data, selection);
      clear();
      if (!valid) return;
      if (from) {
        origin = from;
        target.firstChild.after(back);
      }
      target.tabIndex = -1;
      target.focus();
      target.scrollIntoView({ block: 'center' });
    }
    back.addEventListener('click', () => {
      if (back.isConnected) move(origin);
    });
    return { move, clear };
  }
  function traceErrors(data, selection, displayed) {
    if (!matchesTrace(data, selection) || displayed.some(({ span }) => span.traceId !== selection.traceId))
      return null;
    return displayed.filter(({ span }) => span.error === true).map(({ row }) => row);
  }
  function traceParents(data, selection, displayed) {
    const parents = new Map();
    if (!matchesTrace(data, selection) || !Array.isArray(data.spans) ||
        data.spans.some(span => span.traceId !== selection.traceId))
      return parents;
    // Drawing suppresses duplicate IDs. Keep those ambiguous even if only one row survived.
    const unique = new Map();
    for (const span of data.spans) {
      const id = span.spanId;
      if (typeof id === 'string' && id.trim()) unique.set(id, unique.has(id) ? null : span);
    }
    const rows = new Map(displayed.map(({ span, row }) => [span, row]));
    const safe = new Map();
    for (const { span } of displayed) {
      const path = new Set();
      let current = span;
      while (current && !safe.has(current) && !path.has(current)) {
        path.add(current);
        current = unique.get(current.parentSpanId);
      }
      // A missing ancestor ends collection. A duplicate (null) or a cycle invalidates this path.
      const valid = current === undefined || safe.get(current) === true;
      for (const item of path) safe.set(item, valid);
      const parent = unique.get(span.parentSpanId);
      if (valid && unique.get(span.spanId) === span && rows.has(parent))
        parents.set(span, rows.get(parent));
    }
    return parents;
  }
  function traceAncestors(parents, displayed) {
    // traceParents already excludes cycles. Cache shared paths regardless of row order.
    const above = new Map(displayed.map(({ span, row }) => [row, parents.get(span)]));
    const highest = new Map();
    const jumps = new Map();
    for (const [span, parent] of parents) {
      if (!above.get(parent)) continue;
      const path = [];
      let top = parent;
      while (above.get(top) && !highest.has(top)) {
        path.push(top);
        top = above.get(top);
      }
      top = highest.get(top) ?? top;
      for (const row of path) highest.set(row, top);
      jumps.set(span, top);
    }
    return jumps;
  }
  function traceChildren(parents, displayed) {
    const groups = new Map();
    for (const item of displayed) {
      const parent = parents.get(item.span);
      if (!parent) continue;
      if (!groups.has(parent)) groups.set(parent, []);
      groups.get(parent).push(item);
    }
    return groups;
  }
  function errorChildren(children) {
    return children.filter(({ span }) => span.error === true);
  }
  function childPage(children, page = 0) {
    const size = 10;
    const start = page * size;
    return { items: children.slice(start, start + size), pages: Math.ceil(children.length / size) };
  }

  function searchChildren(children, query, field = 'spanId') {
    const needle = query.trim();
    if (!needle) return children;
    return children.filter(({ span }) => {
      const value = field === 'method' ? span.method : span.spanId;
      return typeof value === 'string' && value.includes(needle);
    });
  }
  function childNanos(span) {
    const time = interval(span);
    return time ? time.end - time.start : null;
  }
  function untimedChildren(children) {
    return children.filter(({ span }) => childNanos(span) === null);
  }
  function childDuration(span) {
    const nanos = childNanos(span);
    if (nanos === null) return '시간 확인 불가';
    const fraction = String(nanos % 1000000n).padStart(6, '0').replace(/0+$/, '');
    return String(nanos / 1000000n) + (fraction ? '.' + fraction : '') + ' ms';
  }
  function orderChildren(children) {
    return children.map(child => ({ child, nanos: childNanos(child.span) ?? -1n }))
      .sort((a, b) => a.nanos === b.nanos ? 0 : a.nanos > b.nanos ? -1 : 1)
      .map(item => item.child);
  }
  function longestChild(children) {
    let target = null, maximum = -1n, ties = 0, excluded = 0;
    for (const { span, row } of children) {
      const duration = childNanos(span);
      if (duration === null) {
        excluded++;
        continue;
      }
      if (duration > maximum) {
        maximum = duration;
        target = row;
        ties = 1;
      } else if (duration === maximum) ties++;
    }
    return { target: children.length - excluded >= 2 ? target : null, ties, excluded };
  }
  function traceSiblings(groups) {
    const siblings = new Map();
    for (const group of groups.values()) {
      if (group.length < 2) continue;
      group.forEach(({ span }, index) => {
        siblings.set(span, { previous: group[index - 1], next: group[index + 1] });
      });
    }
    return siblings;
  }
  function errorIndex(current, step, count) {
    if (current < 0) return step > 0 ? 0 : count - 1;
    return (current + step + count) % count;
  }
  function traceMethod(data, span, selection) {
    const { build } = selection;
    const candidates = span.symbolCandidates;
    if (!matchesTrace(data, selection) || span.traceId !== selection.traceId ||
        span.symbolStatus !== 'unique-name-resolved' || !Array.isArray(candidates) ||
        candidates.length !== 1) return null;
    const candidate = candidates[0];
    if (candidate?.module !== build.module || candidate.class !== span.class ||
        candidate.name !== span.method) return null;
    const method = [candidate.module, candidate.class, candidate.name, candidate.descriptor];
    return method.every(value => typeof value === 'string' && value.trim()) ? method : null;
  }
  function filterTraces(traces, query) {
    const term = query.trim().toLowerCase();
    return traces.filter(row => typeof row?.traceId === 'string' &&
      row.traceId.trim() && row.traceId.toLowerCase().includes(term));
  }
  function selectedTraceIndex(selection, query, confirmed) {
    if (!confirmed?.() || !query.trim()) return -1;
    const rows = filterTraces(selection.traces, '');
    const id = selection.traceId;
    const index = rows.findIndex(row => row.traceId === id);
    if (index < 0 || filterTraces([rows[index]], query).length ||
        rows.some((row, i) => i !== index && row.traceId === id)) return -1;
    return index;
  }
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { selectedTraceIndex, tracePageGuard, replaceTracePage, appendTracePage, traceSelection, traceUpdate, traceNavigation, traceMethod, filterTraces, traceErrors, traceParents, traceAncestors, traceChildren, errorChildren, untimedChildren, searchChildren, childPage, childDuration, orderChildren, longestChild, traceSiblings, errorIndex };
    return;
  }
  const $ = id => document.getElementById(id);
  const state = {
    linkedSource:null, mode: null, snapshots: [], snapOffset: 0, snapMore: false, ref: null, ready: false,
    analyzer: 'wala', methods: [], methodOffset: 0, methodMore: false,
    method: null, inspected: null, traces: [], traceOffset: 0, traceSource: null,
    methodTraceOffset: 0, methodTraceBusy: false,
    traceId: null, graphScale: 1, graphCenter: [0, 0], graphBounds: [800, 480], graphRoot: null,
    rev: {}, controllers: {}
  };
  let methodTimer;
  const endpoints = Object.fromEntries(
    ['snapshots', 'snapshot', 'methods', 'graph', 'method-traces', 'traces', 'trace', 'context']
      .map(name => [name, '/api/' + name])
  );
  const reasons = {
    DIAGNOSTICS_NOT_COLLECTED: '분석기의 진단 목록을 수집하지 못했어요',
    DIAGNOSTIC_COUNT_MISMATCH: '진단 목록과 분석기 집계가 일치하지 않아요',
    GRAPH_INCOMPLETE: '그래프의 메서드와 분석 목록을 대조할 수 없어요',
    ANALYZER_UNRESOLVED: '분석기 전체에 미해결 항목이 있어요',
    ANALYZER_EXCLUDED: '분석기 전체에 제외한 항목이 있어요',
    DANGLING_STATIC_CALLS: '분석 목록 밖으로 이어지는 호출 후보가 있어요',
    DEPTH_LIMIT: '표시 깊이 상한에 도달했어요',
    NODE_LIMIT: '메서드 표시 상한에 도달했어요',
    EDGE_LIMIT: '호출 근거 표시 상한에 도달했어요',
    TIME_BUDGET: '조회 시간 상한에 도달했어요',
    ROOT_NOT_IN_ANALYZER: '이 분석기에 시작 메서드가 없어요',
    HISTORY_NOT_COLLECTED: '선택한 분석 이력이 없어요',
    PARENT_EXTERNAL_OR_NOT_COLLECTED: '수집 범위 밖이거나 수집되지 않은 부모가 있어요',
    BUILD_IDENTITY_MISMATCH: '실행 기록의 빌드가 선택한 분석본과 달라요',
    TELEMETRY_CONFIG_MISMATCH: '실행 기록의 계측 설정이 달라요',
    MISSING_TELEMETRY_CONFIG: '대조할 계측 설정이 없어요',
    MISSING_CAPTURE_TELEMETRY_CONFIG: '실행 기록에서 계측 설정을 확인할 수 없어요',
    MISSING_BUILD_IDENTITY: '일부 실행 기록의 정확한 빌드를 확인할 수 없어요',
    METHOD_NOT_INDEXED: '선택한 분석기에 이 메서드의 식별자가 없어요',
    AMBIGUOUS_CODE_SYMBOL: '같은 클래스와 메서드 이름에 해당하는 식별자가 여러 개예요',
    NO_MATCHING_SPANS: '이 조건에 일치하는 실행 구간이 없어요',
    TRACE_CAPTURE_NOT_CONFIGURED: '실행 기록 파일이 설정되지 않았어요',
    INVALID_SPAN_TIMESTAMP: '시작·종료 시간이 없거나 올바르지 않은 기록이 있어요',
    INVALID_SPAN_ID: '올바르지 않은 실행 구간 식별자가 있어요',
    DUPLICATE_RESOURCE_ATTRIBUTE: '수집된 리소스의 속성이 중복된 기록이 있어요',
    DUPLICATE_SPAN_ATTRIBUTE: '수집된 실행 구간의 속성이 중복된 기록이 있어요',
    CONFLICTING_SPAN_REPLAY: '같은 실행 구간 식별자로 서로 다른 기록이 들어왔어요',
    OUTPUT_BYTE_LIMIT: '실행 기록 수집 용량 상한에 도달했어요',
    PER_TRACE_RECORD_LIMIT: '한 Trace의 기록 상한에 도달했어요',
    TRACE_CANDIDATE_LIMIT: '한 메서드에서 조회할 수 있는 Trace 후보 수의 상한에 도달했어요'
  };
  const methodTraceMessages = {
    MATCHED: '선택한 메서드와 일치하는 Trace를 찾았어요.',
    PARTIAL: '수집 범위나 메서드 식별에 제한이 있어요.',
    EMPTY: '이번 캡처에서 일치하는 실행 구간을 찾지 못했어요.',
    UNRESOLVED: '이 메서드의 실행 근거를 확인할 수 없어요.',
    MISMATCH: '선택한 분석본과 일치하는 실행 버전을 확인할 수 없어요.'
  };
  function el(tag, props = {}, children = []) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (key === 'text') node.textContent = value;
      else if (key === 'class') node.className = value;
      else node.setAttribute(key, value);
    }
    node.append(...children);
    return node;
  }
  function svg(tag, props = {}) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(props)) node.setAttribute(key, value);
    return node;
  }
  function raw(id, value) { $(id).textContent = value == null ? '' : JSON.stringify(value, null, 2); }
  function status(id, message, kind = '') {
    $(id).className = 'state ' + kind;
    $(id).textContent = message;
  }
  function invalidate(...slots) {
    for (const slot of slots) {
      state.rev[slot] = (state.rev[slot] || 0) + 1;
      state.controllers[slot]?.abort();
    }
  }
  function begin(slot) {
    invalidate(slot);
    return state.rev[slot];
  }
  function current(slot, revision) { return state.rev[slot] === revision; }
  function refParams() { return { run_id: state.ref.run_id, index_sha256: state.ref.index_sha256 }; }
  function exactSymbol(method) { return method ? JSON.stringify(method) : ''; }
  function fullSymbol(method) { return method ? method[0] + ' · ' + method[1] + '#' + method[2] + method[3] : ''; }
  function simpleClass(name) { return String(name || '').split('.').pop(); }
  function classLabel(name, methods = state.methods) {
    const short = simpleClass(name);
    const same = new Set(methods.filter(m => simpleClass(m[1]) === short).map(m => m[1]));
    return same.size > 1 ? short + ' [' + String(name).split('.').slice(0, -1).join('.') + ']' : short;
  }
  function readableDescriptor(descriptor) {
    // Display names only. Exact JVM descriptors remain in details and query keys.
    const names = { B: 'byte', C: 'char', D: 'double', F: 'float', I: 'int',
      J: 'long', S: 'short', Z: 'boolean', V: 'void' };
    let position = 1;
    function type() {
      let dimensions = '';
      while (descriptor[position] === '[') { dimensions += '[]'; position++; }
      const code = descriptor[position++];
      if (code === 'L') {
        const end = descriptor.indexOf(';', position);
        if (end < 0) throw new Error('descriptor');
        const name = descriptor.slice(position, end).split('/').pop().split('$').pop();
        position = end + 1;
        return name + dimensions;
      }
      if (!names[code]) throw new Error('descriptor');
      return names[code] + dimensions;
    }
    try {
      if (descriptor[0] !== '(') return descriptor;
      const args = [];
      while (position < descriptor.length && descriptor[position] !== ')') args.push(type());
      if (descriptor[position++] !== ')') return descriptor;
      return '(' + args.join(', ') + ') → ' + type();
    } catch { return descriptor; }
  }
  function reasonText(values = []) {
    return [...new Set(values)].map(value => reasons[value] || value).join(' · ');
  }
  function clearAccess(message) {
    clearTimeout(methodTimer);
    invalidate(...Object.keys(state.rev));
    for (const controller of Object.values(state.controllers)) controller.abort();
    Object.assign(state, { mode: null, snapshots: [], traces: [], ref: null, ready: false, traceId: null });
    clearMethods('');
    for (const id of ['snapshotList', 'identityTitle', 'identitySummary', 'identityAssurance', 'identityFields',
      'snapshotRaw', 'inventorySummary', 'selectedMethodLabel', 'symbolDetail', 'traceList', 'traceSource',
      'traceBuild', 'traceTitle', 'traceState', 'traceView', 'traceRaw', 'traceListState', 'queryTime']) {
      $(id).textContent = '';
    }
    $('snapshotFilter').value = $('methodSearch').value = traceFilter.value = '';
    traceCount.textContent = '';
    confirmTrace(null);
    $('moreSnapshots').hidden = $('evidence').hidden = true;
    $('buildPicker').open = true;
    $('buildPickerSummary').textContent = '접근이 중단됐어요';
    document.dispatchEvent(new CustomEvent('evidence-context', { detail: null }));
    status('snapshotState', message, 'error');
  }
  async function get(name, params = {}, slot = name) {
    const controller = new AbortController();
    state.controllers[slot] = controller;
    const response = await fetch(endpoints[name] + '?' + new URLSearchParams(params), {
      signal: controller.signal, headers: { Accept: 'application/json' }
    });
    const denied = response.status === 401 || response.status === 403;
    let data;
    try { data = await response.json(); }
    catch {
      if (!denied) {
        if (controller.signal.aborted) throw new DOMException('Aborted', 'AbortError');
        throw new Error('서버 응답을 읽을 수 없어요.');
      }
    }
    if (denied) {
      const message = data?.message || '조회 권한을 확인해 주세요.';
      clearAccess(message);
      throw new Error(message);
    }
    if (!response.ok) throw new Error(data.message || '조회에 실패했어요.');
    if (controller.signal.aborted) throw new DOMException('Aborted', 'AbortError');
    // A restarted server can reuse this tab's port with a different data source.
    const mode = response.headers.get('X-JJAM-TONG-Evidence-Mode');
    if (!mode || mode !== (name === 'context' ? data.mode : state.mode)) {
      state.mode = null;
      throw new Error('데이터 출처가 달라졌거나 확인되지 않아요. 페이지를 새로고침해 주세요.');
    }
    $('queryTime').textContent = '마지막 조회 ' + new Date().toLocaleTimeString('ko-KR');
    return data;
  }
  async function loadContext() {
    let detail = null;
    let message = '출처를 확인하지 못했어요. 목록을 새로고침해 주세요.';
    try { detail = await get('context'); }
    catch (error) { message = error.message; }
    document.dispatchEvent(new CustomEvent('evidence-context', { detail }));
    if (detail?.mode === 'local-read-only' || detail?.mode === 'synthetic-preview') {
      state.mode = detail.mode;
      state.storedIngest = detail.traceSource === "stored-ingest";
      state.linkedSource = detail.linkedSource;
      loadSnapshots(true);
    } else {
      status('snapshotState', message, 'error');
    }
  }
  function identityRows(data) {
    const build = data.buildIdentity;
    const fields = [
      ['분석 ID', data.ref.run_id], ['분석 해시', data.ref.index_sha256],
      ['저장소', build.repository], ['커밋', build.revision], ['빌드', build.build],
      ['모듈', build.module], ['JAR 해시', build.artifactSha256],
      ['스키마', data.schema], ['분석 설정 해시', data.analysisConfigSha256]
    ];
    $('identityFields').replaceChildren(...fields.map(([key, value]) =>
      el('div', {}, [el('dt', { text: key }), el('dd', { text: value })])));
    $('identitySummary').textContent = build.module + ' · ' + data.ref.run_id +
      ' · 커밋 ' + build.revision.slice(0, 12);
    const coverage = data.coverage[state.analyzer];
    $('inventorySummary').textContent = '메서드 ' + coverage.inventoryMethods +
      ' · 호출 근거 ' + coverage.indexedCalls + ' · 전체 미해결 목록 ' + coverage.unresolved;
  }
  async function loadSnapshots(reset = false) {
    const revision = begin('snapshots');
    if (reset) { state.snapOffset = 0; state.snapshots = []; }
    $('snapshotList').replaceChildren();
    $('moreSnapshots').hidden = true;
    status('snapshotState', '분석본을 불러오는 중…', 'loading');
    try {
      const data = await get('snapshots', { limit: 50, offset: state.snapOffset });
      if (!current('snapshots', revision)) return;
      state.snapshots.push(...data.snapshots);
      state.snapOffset = data.offset + data.snapshots.length;
      state.snapMore = data.hasMore;
      renderSnapshots();
      $('moreSnapshots').hidden = !data.hasMore;
    } catch (error) {
      if (current('snapshots', revision) && error.name !== 'AbortError')
        status('snapshotState', error.message, 'error');
    }
  }
  function renderSnapshots() {
    const filter = $('snapshotFilter').value.toLocaleLowerCase();
    const matching = state.snapshots.filter(item =>
      [item.ref.run_id, item.ref.index_sha256, ...Object.values(item.buildIdentity)]
        .join(' ').toLocaleLowerCase().includes(filter));
    $('snapshotList').replaceChildren(...matching.map(item => {
      const active = state.ref && item.ref.run_id === state.ref.run_id &&
        item.ref.index_sha256 === state.ref.index_sha256;
      const button = el('button', { class: 'snapshot' + (active ? ' active' : ''),
        'aria-pressed': String(!!active), 'data-run': item.ref.run_id }, [
        el('strong', { text: item.buildIdentity.build }),
        el('small', { text: item.ref.run_id }),
        el('small', { text: item.buildIdentity.module + ' · ' + item.buildIdentity.revision.slice(0, 12) }),
        el('small', { text: '분석 해시 ' + item.ref.index_sha256.slice(0, 12) })
      ]);
      if (Number.isInteger(item.recordedRequests)) {
        button.append(el('small', { text: item.recordedRequests ?
          '이 빌드에 연결한 Trace ' + item.recordedRequests + '건' : '연결한 Trace 없음 · 비교 가능' }));
      }
      button.addEventListener('click', () => selectSnapshot(item.ref));
      return button;
    }));
    status('snapshotState', !state.snapshots.length ? '저장된 분석본이 없어요.'
      : !matching.length ? '현재 불러온 목록에 검색 결과가 없어요.'
      : matching.length + '개 · 분석 ID 문자열 역순 (시간순 아님)');
  }
  function clearGraph(message = '메서드를 선택하면 호출 후보를 조회해요.') {
    invalidate('graph');
    state.method = null;
    state.inspected = null;
    resetMethodTraces();
    state.graphRoot = null;
    $('graphLayer').replaceChildren();
    $('graphNotes').replaceChildren();
    $('graphCounts').textContent = '';
    $('graphTitle').textContent = '호출 후보 그래프';
    $('methodSelection').hidden = true;
    raw('graphRaw', null);
    status('graphState', message);
  }
  function clearMethods(message = '메서드를 불러오는 중…') {
    invalidate('methods');
    state.methods = [];
    state.methodOffset = 0;
    $('methodList').replaceChildren();
    $('moreMethods').hidden = true;
    status('methodState', message, 'loading');
    clearGraph();
  }
  async function selectSnapshot(ref) {
    clearTimeout(methodTimer);
    invalidate('snapshot', 'methods', 'graph', 'traces', 'trace');
    const revision = begin('selected');
    state.ref = ref;
    state.build = null;
    state.ready = false;
    clearMethods();
    state.traces = [];
    traceCount.textContent = '';
    confirmTrace(null);
    $('traceListState').textContent = '';
    $('moreTraces').hidden = true;
    $('traceList').replaceChildren();
    $('traceView').replaceChildren();
    $('identityFields').replaceChildren();
    $('identityTitle').textContent = '분석본을 확인하는 중…';
    $('identityAssurance').textContent = '';
    $('identitySummary').textContent = ref.run_id;
    $('buildPickerSummary').textContent = ref.run_id + ' · 확인 중';
    $('inventorySummary').textContent = '';
    $('traceBuild').textContent = '관측 결과';
    $('traceTitle').textContent = '저장된 실행 기록';
    raw('snapshotRaw', null);
    raw('traceRaw', null);
    status('traceState', '선택한 분석본과 실행 기록을 대조해요.');
    renderSnapshots();
    $('welcome').hidden = true;
    $('evidence').hidden = false;
    try {
      const data = await get('snapshot', refParams());
      if (!current('selected', revision)) return;
      $('identityTitle').textContent = data.buildIdentity.build;
      $('traceBuild').textContent = '선택한 빌드 · ' + data.buildIdentity.build;
      $('identityAssurance').textContent = data.identityAssurance;
      identityRows(data);
      raw('snapshotRaw', data);
      state.build = data.buildIdentity;
      state.ready = true;
      $('buildPickerSummary').textContent = data.buildIdentity.build + ' · ' + data.ref.run_id;
      $('buildPicker').open = false;
      loadMethods(true);
      loadTraces('first');
      if (state.traceId) loadTrace();
    } catch (error) {
      if (!current('selected', revision) || error.name === 'AbortError') return;
      $('identityTitle').textContent = '분석본을 조회하지 못했어요';
      $('buildPickerSummary').textContent = ref.run_id + ' · 조회 실패';
      $('buildPicker').open = true;
      $('identityAssurance').textContent = error.message;
      status('methodState', error.message, 'error');
      status('traceState', error.message, 'error');
    }
  }
  async function loadMethods(reset = false) {
    if (!state.ready) return;
    if (reset) clearMethods();
    const revision = begin('methods');
    status('methodState', '메서드를 불러오는 중…', 'loading');
    $('moreMethods').hidden = true;
    try {
      const data = await get('methods', { ...refParams(), analyzer: state.analyzer,
        q: $('methodSearch').value, limit: 80, offset: state.methodOffset });
      if (!current('methods', revision)) return;
      state.methods.push(...data.methods);
      state.methodOffset = data.offset + data.methods.length;
      renderMethods();
      status('methodState', !data.total ? '검색 조건에 맞는 메서드가 없어요.'
        : data.total + '개 중 ' + state.methods.length + '개 · ' + data.analyzer);
      $('moreMethods').hidden = !data.hasMore;
      if (reset && !state.method && state.methods.length) {
        selectMethod(state.methods[0]);
        const active = $('methodList').querySelector('.active');
        if (active) $('methodList').scrollTop = active.offsetTop;
      }
    } catch (error) {
      if (current('methods', revision) && error.name !== 'AbortError')
        status('methodState', error.message + ' 검색 조건을 바꿔 다시 시도해주세요.', 'error');
    }
  }
  function renderMethods() {
    $('methodList').replaceChildren(...state.methods.map(method => {
      const active = exactSymbol(state.method) === exactSymbol(method);
      const button = el('button', { class: 'method' + (active ? ' active' : ''),
        'aria-pressed': String(active), title: fullSymbol(method) }, [
        el('strong', { text: classLabel(method[1]) + '.' + method[2] }),
        el('small', { text: readableDescriptor(method[3]) })
      ]);
      button.addEventListener('click', () => selectMethod(method, document.activeElement === button));
      return button;
    }));
  }
  function selectMethod(method, restoreFocus = false) {
    state.method = method;
    inspectMethod(method);
    renderMethods();
    if (restoreFocus) $('methodList').querySelector('.active')?.focus({ preventScroll: true });
    $('graphTitle').textContent = classLabel(method[1]) + '.' + method[2];
    loadGraph();
  }
  function inspectMethod(method) {
    if (exactSymbol(state.inspected) !== exactSymbol(method)) resetMethodTraces();
    state.inspected = method;
    $('selectedMethodLabel').textContent = classLabel(method[1]) + '.' + method[2] + readableDescriptor(method[3]);
    $('symbolDetail').textContent = fullSymbol(method);
    $('methodSelection').hidden = false;
  }
  function setMethodTraceBusy(busy) {
    state.methodTraceBusy = busy;
    for (const id of ['findMethodTraces', 'moreMethodTraces']) $(id).setAttribute('aria-disabled', String(busy));
  }
  function resetMethodTraces() {
    invalidate('method-traces');
    state.methodTraceOffset = 0;
    setMethodTraceBusy(false);
    $('methodTraceResults').hidden = true;
    $('methodTraceList').replaceChildren();
    $('methodTraceSource').textContent = '';
    $('moreMethodTraces').hidden = true;
    status('methodTraceState', '');
  }
  async function loadMethodTraces(more = false) {
    if (!state.ready || !state.inspected || (more && (state.methodTraceBusy || $('moreMethodTraces').hidden))) return;
    const [module, clazz, name, descriptor] = state.inspected;
    if (!more) resetMethodTraces();
    const revision = begin('method-traces');
    setMethodTraceBusy(true);
    $('methodTraceResults').hidden = false;
    status('methodTraceState', '이 메서드의 Trace를 조회하는 중…', 'loading');
    try {
      const data = await get('method-traces', { ...refParams(), analyzer: state.analyzer, module,
        class: clazz, name, descriptor, limit: 20, offset: state.methodTraceOffset });
      if (!current('method-traces', revision)) return;
      renderMethodTracePage(data);
    } catch (error) {
      if (current('method-traces', revision) && error.name !== 'AbortError')
        status('methodTraceState', error.message + ' 다시 조회할 수 있어요.', 'error');
    } finally {
      if (current('method-traces', revision)) setMethodTraceBusy(false);
    }
  }
  function renderMethodTracePage(data) {
    const list = $('methodTraceList');
    const more = $('moreMethodTraces');
    const linked = data.status === 'MATCHED' || data.status === 'PARTIAL';
    const candidates = linked ? data.traces : [];
    if (!linked) list.replaceChildren();
    const buttons = candidates.map(trace => {
      const button = el('button', { class: 'trace-item', type: 'button' }, [
        el('strong', { text: trace.traceId }),
        el('small', { text: '일치하는 구간 기록 ' + trace.matchingSpanRecords + '개' })
      ]);
      button.addEventListener('click', () => {
        selectTab(tabs.find(tab => tab.dataset.tab === 'trace'));
        traceFilter.value = '';
        selectTrace(trace.traceId);
        $('traceTitle').focus();
      });
      return button;
    });
    list.append(...buttons);
    state.methodTraceOffset = data.offset + candidates.length;
    const hasNext = data.hasMore && candidates.length > 0;
    if (!hasNext && document.activeElement === more) (buttons[0] || $('findMethodTraces')).focus();
    more.hidden = !hasNext;
    const summary = [methodTraceMessages[data.status] || '조회 상태를 확인할 수 없어요.'];
    if (list.childElementCount) summary.push('불러온 Trace ' + list.childElementCount + '개');
    const details = reasonText(data.reasons.filter(reason => data.status !== 'EMPTY' || reason !== 'NO_MATCHING_SPANS'));
    if (details) summary.push(details);
    status('methodTraceState', summary.join(' · '), data.status === 'MISMATCH' ? 'error' : '');
    const source = data.source === 'synthetic-sample' ? '합성 예제의 실행 기록만 대조합니다.'
      : data.source === 'live-file' ? '저장한 기록과 새로 수집한 실행 구간을 함께 대조합니다.'
        : data.source === 'startup-file-capture' ? '서버 시작 시 읽은 로컬 캡처에 포함된 실행만 확인할 수 있어요.' : '';
    $('methodTraceSource').textContent = source + (list.childElementCount
      ? ' 선택한 분석본에서 클래스와 메서드 이름이 가리키는 서명이 하나일 때만 연결해요.' : '');
  }
  async function loadGraph() {
    if (!state.ready || !state.method) return;
    const revision = begin('graph');
    $('graphLayer').replaceChildren();
    $('graphNotes').replaceChildren();
    $('graphCounts').textContent = '';
    raw('graphRaw', null);
    status('graphState', '호출 후보를 조회하는 중…', 'loading');
    try {
      const [module, clazz, name, descriptor] = state.method;
      const data = await get('graph', { ...refParams(), analyzer: state.analyzer, module,
        class: clazz, name, descriptor, depth: $('depth').value, nodes: 80, edges: 200 });
      if (!current('graph', revision)) return;
      const request = data.request;
      if (request?.ref?.run_id !== state.ref.run_id || request.ref.index_sha256 !== state.ref.index_sha256 ||
          request.analyzer !== state.analyzer || exactSymbol(request.root) !== exactSymbol(state.method)) {
        status('graphState', '분석본이나 메서드가 달라 호출 후보를 확인할 수 없어요.', 'error');
        return;
      }
      raw('graphRaw', data);
      renderGraph(data);
    } catch (error) {
      if (current('graph', revision) && error.name !== 'AbortError')
        status('graphState', error.message + ' 깊이를 줄이거나 메서드를 다시 선택해주세요.', 'error');
    }
  }
  const diagnosticHints = {
    NORMAL_DECLARATION: '본문이 없는 정상 선언 · 실행 경로는 구현체에서 확인하세요.',
    BODY_UNAVAILABLE: '본문 미확보 · 해당 빌드에 메서드 본문이 포함됐는지 확인하세요.',
    CALL_RESOLUTION_FAILED: '호출 대상 해석 실패 · 의존성과 대상 메서드 서명을 확인하세요.',
    DECLARATION_RESOLUTION_FAILED: '선언 해석 실패 · 소스와 의존성 구성을 확인하세요.',
    UNSUPPORTED: '미지원 구조 · 분석기의 지원 범위를 확인하세요.',
    EXCLUDED: '분석 제외 · 패키지 포함 조건을 확인하세요.',
    DANGLING_CALL: '목록 밖 호출 · 대상 모듈의 수집 범위를 확인하세요.',
    UNCLASSIFIED: '유형 미확인 · 해당 버전의 분석기 진단을 확인하세요.'
  };
  function diagnosticDetails(report, root) {
    const scope = { selected: '선택 경로', outside: '경로 밖', unknown: '영향 미확인' };
    const rows = report.items.map(item => {
      const label = item.kind === 'NORMAL_DECLARATION' ? '정상 선언' : scope[item.scope];
      const symbol = (fullSymbol(item.method) || '메서드 식별 정보 없음') +
        (item.target ? ' → ' + fullSymbol(item.target) : '');
      return el('li', {}, [
        el('strong', { text: label }),
        el('code', { text: symbol }),
        el('span', { text: diagnosticHints[item.kind] || diagnosticHints.UNCLASSIFIED })
      ]);
    });
    const rootName = classLabel(root[1]) + '.' + root[2] + readableDescriptor(root[3]).split(' → ')[0];
    const details = el('details', { class: 'diagnostics' }, [
      el('summary', { title: fullSymbol(root), text: rootName + ' 기준 진단과 확인 방법' +
        (report.normalDeclarations ? ' · 정상 선언 ' + report.normalDeclarations + '건' : '') }),
      el('ul', {}, rows)
    ]);
    if (report.truncated) details.append(el('p', { text: '상세 목록은 ' + rows.length + '건까지만 표시합니다.' }));
    return details;
  }
  function renderGraph(data) {
    const methods = data.methods || [], calls = data.calls || [], root = data.request.root;
    const rootKey = exactSymbol(root);
    const layer = $('graphLayer');
    layer.replaceChildren();
    $('graphCounts').textContent = '메서드 ' + methods.length + ' · 호출 근거 ' + calls.length;
    const notes = [];
    const report = data.diagnostics?.policy === 'jjamtong.graph-diagnostics.v1' ? data.diagnostics : null;
    const limits = report ? data.reasons.filter(reason =>
      !['ANALYZER_UNRESOLVED', 'ANALYZER_EXCLUDED', 'DANGLING_STATIC_CALLS'].includes(reason)) : data.reasons;
    const incomplete = limits.filter(reason =>
      ['DIAGNOSTICS_NOT_COLLECTED', 'DIAGNOSTIC_COUNT_MISMATCH', 'GRAPH_INCOMPLETE'].includes(reason));
    const otherLimits = limits.filter(reason => !incomplete.includes(reason));
    if (otherLimits.length) notes.push(reasonText(otherLimits));
    if (!report && data.coverage.inventoryMethods !== undefined) {
      notes.push('분석기 전체: 메서드 ' + data.coverage.inventoryMethods + ', 미해결 ' +
        data.coverage.unresolved + ', 목록 밖 호출 ' + data.coverage.danglingCalls +
        '. 선택한 흐름에서 발생했다는 뜻은 아니에요.');
    }
    $('graphNotes').replaceChildren(...notes.map(text => el('div', { class: 'notice', text })));
    if (!methods.length) {
      status('graphState', '선택한 분석기에서 호출 후보를 확인할 수 없어요. ' + reasonText(data.reasons));
      return; // Never invent even a root when the analyzer did not return it.
    }
    let summary = data.status === 'PARTIAL' ? '부분 결과' : '정적 호출 후보';
    if (report) {
      if (incomplete.length) summary += ' · ' + reasonText(incomplete);
      else summary += ' · 선택 경로 진단 ' + report.selected + '건 · 경로 밖 ' + report.outside +
        '건 · 영향 미확인 ' + report.unknown + '건';
      if (report.items.length) $('graphNotes').prepend(diagnosticDetails(report, root));
    } else if (data.status === 'PARTIAL') {
      summary += ' · 알려진 분석 한계가 있어요.';
    }
    status('graphState', summary);
    const map = new Map(methods.map(method => [exactSymbol(method), method]));
    const adjacency = new Map([...map.keys()].map(key => [key, []]));
    const keyOf = item => exactSymbol([item.module, item.class, item.name, item.descriptor]);
    for (const call of calls) {
      const from = keyOf(call.caller), to = keyOf(call.target);
      if (map.has(from) && map.has(to)) adjacency.get(from).push(to);
    }
    const levels = new Map(), queue = [];
    if (map.has(rootKey)) { levels.set(rootKey, 0); queue.push(rootKey); }
    for (let i = 0; i < queue.length; i++) {
      for (const to of adjacency.get(queue[i]) || []) {
        if (!levels.has(to)) { levels.set(to, levels.get(queue[i]) + 1); queue.push(to); }
      }
    }
    for (const key of map.keys()) if (!levels.has(key)) levels.set(key, 0);
    const groups = new Map();
    for (const [key, level] of levels) {
      if (!groups.has(level)) groups.set(level, []);
      groups.get(level).push(key);
    }
    const positions = new Map(), nodeWidth = 230, nodeHeight = 68;
    for (const [level, keys] of groups) {
      keys.sort().forEach((key, index) => positions.set(key, { x: 40 + level * 300, y: 40 + index * 106 }));
    }
    state.graphBounds = [
      Math.max(400, ...[...positions.values()].map(pos => pos.x + nodeWidth + 60)),
      Math.max(240, ...[...positions.values()].map(pos => pos.y + nodeHeight + 50))
    ];
    const defs = svg('defs');
    const marker = svg('marker', { id: 'candidate-arrow', markerWidth: 7, markerHeight: 7,
      refX: 6, refY: 3.5, orient: 'auto', markerUnits: 'strokeWidth' });
    marker.append(svg('path', { d: 'M0,0 L7,3.5 L0,7 Z', fill: '#6893af' }));
    defs.append(marker);
    layer.append(defs);
    for (const call of calls) {
      const from = positions.get(keyOf(call.caller)), to = positions.get(keyOf(call.target));
      if (!from || !to) continue;
      const x1 = from.x + nodeWidth, y1 = from.y + nodeHeight / 2, y2 = to.y + nodeHeight / 2;
      const bend = from.x >= to.x
        ? ' C ' + (x1 + 70) + ' ' + (y1 - 70) + ', ' + (to.x - 55) + ' ' + (y2 - 70)
        : ' C ' + (x1 + 32) + ' ' + y1 + ', ' + (to.x - 32) + ' ' + y2;
      const edge = svg('path', { d: 'M ' + x1 + ' ' + y1 + bend + ', ' + to.x + ' ' + y2,
        class: 'edge', 'marker-end': 'url(#candidate-arrow)' });
      const title = svg('title');
      title.textContent = call.kind + ' · 코드상 호출 후보';
      edge.append(title);
      layer.append(edge);
    }
    for (const [key, method] of map) {
      const position = positions.get(key);
      const node = svg('g', { class: 'node' + (key === rootKey ? ' root' : ''),
        transform: 'translate(' + position.x + ' ' + position.y + ')',
        tabindex: 0, role: 'button', 'aria-label': classLabel(method[1], methods) + '.' + method[2] + readableDescriptor(method[3]) });
      const title = svg('title');
      title.textContent = fullSymbol(method);
      const classText = svg('text', { x: 14, y: 25, class: 'class-text' });
      const label = classLabel(method[1], methods);
      classText.textContent = label.length > 27 ? label.slice(0, 25) + '…' : label;
      const methodText = svg('text', { x: 14, y: 48, class: 'method-text' });
      const methodLabel = method[2] + readableDescriptor(method[3]).split(' → ')[0];
      methodText.textContent = methodLabel.length > 33 ? methodLabel.slice(0, 31) + '…' : methodLabel;
      node.append(svg('rect', { width: nodeWidth, height: nodeHeight, rx: 10 }), title, classText, methodText);
      const inspect = () => {
        layer.querySelectorAll('.selected').forEach(item => item.classList.remove('selected'));
        node.classList.add('selected');
        inspectMethod(method);
      };
      node.addEventListener('click', inspect);
      node.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); inspect(); }
      });
      layer.append(node);
    }
    state.graphRoot = positions.get(rootKey) || positions.values().next().value;
    focusGraph();
  }
  function transformGraph() {
    const [width, height] = state.graphBounds;
    const [cx, cy] = state.graphCenter;
    const scale = state.graphScale;
    $('graphSvg').setAttribute('viewBox',
      [cx - width / scale / 2, cy - height / scale / 2, width / scale, height / scale].join(' '));
    const pixelScale = $('graphSvg').getScreenCTM()?.a || 1;
    $('graphSvg').classList.toggle('overview', pixelScale < 0.65);
    $('graphSvg').classList.toggle('dense-overview', pixelScale < 0.4);
    $('graphZoomHint').textContent = pixelScale < 0.65
      ? '전체 관계를 보는 배율이에요. 확대하거나 시작점으로 돌아가면 메서드를 읽을 수 있어요.'
      : '메서드 보기 · 빈 곳을 드래그해 이동하고 노드를 선택해 상세를 확인하세요.';
  }
  function fitGraph() {
    state.graphScale = 1;
    state.graphCenter = state.graphBounds.map(value => value / 2);
    transformGraph();
  }
  function focusGraph() {
    if (!state.graphRoot) return;
    const rect = $('graphViewport').getBoundingClientRect();
    const [width, height] = state.graphBounds;
    const fit = Math.min((rect.width || 650) / width, (rect.height || 450) / height);
    state.graphScale = Math.min(5, Math.max(1, 0.9 / fit));
    const horizontalOffset = rect.width < 500 ? 0.05 : 0.22;
    state.graphCenter = [state.graphRoot.x + 115 + width / state.graphScale * horizontalOffset,
      state.graphRoot.y + 34 + height / state.graphScale * 0.2];
    transformGraph();
  }
  function tracePageGuard(selection) {
    const { mode, linkedSource, traceSource, traceOffset, ref, build } = selection;
    const revision = selection.rev.traces;
    const identity = { ...build };
    const run = ref?.run_id, index = ref?.index_sha256;
    return () => Boolean(mode && selection.mode === mode && selection.ready &&
      selection.linkedSource === linkedSource && selection.rev.traces === revision &&
      selection.traceSource === traceSource && selection.traceOffset === traceOffset &&
      run && selection.ref?.run_id === run && index && selection.ref?.index_sha256 === index &&
      sameTraceBuild(identity, selection.build));
  }
  function appendTracePage(selection, data) {
    if (!selection.traceSource || JSON.stringify(data.source) !== JSON.stringify(selection.traceSource) ||
        data.offset !== selection.traceOffset || !Array.isArray(data.traces) ||
        (!data.traces.length && data.hasMore)) return false;
    const ids = new Set(selection.traces.map(row => row.traceId));
    for (const row of data.traces) {
      if (!row?.traceId || ids.has(row.traceId)) return false;
      ids.add(row.traceId);
    }
    selection.traces = selection.traces.concat(data.traces);
    selection.traceOffset += data.traces.length;
    return true;
  }
  function replaceTracePage(selection, data) {
    const page = { traces: [], traceOffset: 0, traceSource: data?.source };
    if (!appendTracePage(page, data)) return false;
    Object.assign(selection, page);
    return true;
  }
  async function loadTraces(action = 'next') {
    const retryFirst = action === 'retry-first';
    const reset = retryFirst || action === 'first';
    const revision = begin('traces');
    const offset = reset ? 0 : state.traceOffset;
    const more = $('moreTraces');
    more.onclick = null;
    more.hidden = reset && !retryFirst;
    if (retryFirst) more.textContent = '첫 실행 기록 목록을 불러오는 중…';
    let restart = false;
    if (!reset) more.textContent = '다음 실행 기록을 불러오는 중…';
    more.setAttribute('aria-disabled', 'true');
    const active = tracePageGuard(state);
    status('traceListState', '저장된 실행 기록을 불러오는 중…', 'loading');
    try {
      const data = await get('traces', { ...(state.storedIngest ? refParams() : {}), limit: 50, offset });
      if (!current('traces', revision)) return;
      if (retryFirst && !active()) return;
      if (!(reset ? replaceTracePage(state, data) : active() && appendTracePage(state, data))) {
        more.hidden = true;
        status('traceListState', '목록의 출처나 순서를 확인할 수 없어요. 분석본을 다시 열어 주세요.', 'error');
        return;
      }
      const stored = data.source && typeof data.source === 'object';
      const updated = stored && data.source.updatedAt ? new Date(data.source.updatedAt) : null;
      $('traceSource').textContent = stored
        ? '선택한 분석 버전에 저장된 실행 기록이에요. 새로고침하면 DB를 다시 조회해요. ' +
          (updated && !Number.isNaN(updated.valueOf()) ? '마지막 수집 ' + updated.toLocaleString('ko-KR') + '. ' : '') +
          (data.source.freshness === 'PARTIAL' ? '수집 공백이 있어요.' :
            data.source.freshness === 'NOT_INGESTED' ? '이 분석 버전에는 수집 기록이 없어요.' : '')
        : data.source === 'synthetic-sample' ? '합성 예제에서 만든 실행 기록이에요.'
        : data.source === 'live-file' ? '저장한 기록과 새로 수집한 실행 구간을 함께 대조합니다.'
        : data.source === 'startup-file-capture' ? '서버 시작 시 읽은 실행 기록이에요. 실시간 수집 화면은 아니에요.'
        : data.source === 'not-configured' ? '실행 기록 파일이 설정되지 않았어요.' : '실행 기록의 출처를 확인할 수 없어요.';
      renderTraces();
      status('traceListState', state.traces.length ? '' : '저장된 실행 기록이 없어요.');
      more.textContent = '실행 기록 더 보기';
      if (!data.hasMore) {
        if (document.activeElement === more) traceFilter.focus();
        more.hidden = true;
        return;
      }
    } catch (error) {
      if (!current('traces', revision) || error.name === 'AbortError') return;
      status('traceListState', error.message, 'error');
      if (!active()) {
        more.hidden = true;
        return;
      }
      restart = reset;
      more.textContent = restart ? '첫 실행 기록 목록 다시 불러오기' : '다음 실행 기록 다시 불러오기';
    }
    const canContinue = tracePageGuard(state);
    more.hidden = !canContinue();
    more.removeAttribute('aria-disabled');
    more.onclick = () => { if (canContinue()) loadTraces(restart ? 'retry-first' : 'next'); };
  }
  const traceFilter = el('input', { type: 'search', id: 'traceFilter', autocomplete: 'off',
    placeholder: 'Trace ID 전체 또는 일부', 'aria-controls': 'traceList' });
  const clearFilter = el('button', { type: 'button', class: 'secondary', text: '검색어 지우기' });
  const returnTrace = el('button', { type: 'button', class: 'secondary', text: '선택한 요청으로 돌아가기' });
  returnTrace.hidden = true;
  let confirmedTrace = null;
  function confirmTrace(guard) {
    confirmedTrace = guard;
    returnTrace.hidden = selectedTraceIndex(state, traceFilter.value, guard) < 0;
  }
  returnTrace.addEventListener('click', () => {
    const index = selectedTraceIndex(state, traceFilter.value, confirmedTrace);
    if (index < 0) return;
    traceFilter.value = '';
    renderTraces();
    $('traceList').children[index].focus();
  });
  const traceCount = el('p', { class: 'helper', role: 'status' });
  $('traceListState').before(el('label', { for: 'traceFilter', text: '불러온 요청에서 검색' }),
    traceFilter, clearFilter, traceCount, returnTrace);
  traceFilter.addEventListener('input', renderTraces);
  clearFilter.addEventListener('click', () => {
    traceFilter.value = '';
    renderTraces();
    traceFilter.focus();
  });
  function renderTraces() {
    confirmTrace(confirmedTrace);
    const rows = filterTraces(state.traces, traceFilter.value);
    const focused = $('traceList').contains(document.activeElement)
      ? document.activeElement.querySelector('strong')?.textContent : null;
    traceCount.textContent = state.traces.length
      ? '불러온 ' + state.traces.length + '건 중 ' + (rows.length ? rows.length + '건 표시' : '일치하는 요청 없음')
        + (state.traceId && !rows.some(row => row.traceId === state.traceId)
          ? ' · 선택한 요청은 표시 목록 밖에 있어요.' : '')
      : '';
    $('traceList').replaceChildren(...rows.map(trace => {
      const button = el('button', { class: 'trace-item' + (state.traceId === trace.traceId ? ' active' : ''),
        'aria-pressed': String(state.traceId === trace.traceId) }, [
        el('strong', { text: trace.traceId }),
        el('small', { text: '수집 기록 ' + trace.spanRecords + '개' })
      ]);
      button.addEventListener('click', () => selectTrace(trace.traceId));
      return button;
    }));
    if (focused) {
      const index = rows.findIndex(row => row.traceId === focused);
      ($('traceList').children[index] || traceFilter).focus({ preventScroll: true });
    }
  }
  function selectTrace(traceId) {
    state.traceId = traceId;
    renderTraces();
    loadTrace();
  }
  function validNano(value) {
    return typeof value === 'string' ? /^[0-9]+$/.test(value) : Number.isSafeInteger(value) && value >= 0;
  }
  function interval(span) {
    try {
      if (!validNano(span.startTimeUnixNano) || !validNano(span.endTimeUnixNano)) return null;
      const start = BigInt(span.startTimeUnixNano), end = BigInt(span.endTimeUnixNano);
      if (end < start || end - start > BigInt(Number.MAX_SAFE_INTEGER)) return null;
      return { start, end, duration: Number(end - start) / 1e6 };
    } catch { return null; }
  }
  function traceUpdate(data, selection, previous) {
    const observed = ['OBSERVED', 'PARTIAL'].includes(data.status);
    if (data.traceId !== selection.traceId || (observed && (!matchesTrace(data, selection) ||
        !Array.isArray(data.spans) || !data.spans.length ||
        data.spans.some(span => span.traceId !== selection.traceId)))) {
      throw new Error('선택한 요청과 분석본에 맞는 실행 기록인지 확인할 수 없어요.');
    }
    const json = JSON.stringify(data, null, 2);
    return observed && previous === json ? null : json;
  }
  function traceSelection(selection) {
    const { mode, linkedSource, traceId, ref, build } = selection;
    const revision = selection.rev.trace;
    const identity = { ...build };
    const run = ref?.run_id, index = ref?.index_sha256;
    return () => Boolean(mode && selection.mode === mode && selection.linkedSource === linkedSource &&
      selection.ready && selection.rev.trace === revision && traceId && selection.traceId === traceId &&
      run && selection.ref?.run_id === run && index && selection.ref?.index_sha256 === index &&
      sameTraceBuild(identity, selection.build));
  }
  function clearTraceDetail() {
    confirmTrace(null);
    $('traceView').replaceChildren();
    raw('traceRaw', null);
  }
  async function loadTrace(live = false) {
    if (!state.ready || !state.traceId || !state.mode) return;
    const revision = begin('trace');
    const stillSelected = traceSelection(state);
    if (live) confirmTrace(null);
    if (!live) {
      clearTraceDetail();
      $('traceTitle').textContent = 'Trace ' + state.traceId.slice(0, 12);
      status('traceState', '선택한 빌드와 실행 기록을 대조하는 중…', 'loading');
    }
    try {
      const data = await get('trace', { ...refParams(), trace_id: state.traceId });
      if (!current('trace', revision)) return;
      const json = traceUpdate(data, state, $('traceRaw').textContent);
      confirmTrace(matchesTrace(data, state) ? stillSelected : null);
      if (json === null) return;
      $('traceRaw').textContent = json;
      renderTrace(data);
    } catch (error) {
      if (!current('trace', revision) || error.name === 'AbortError') return;
      clearTraceDetail();
      status('traceState', error.message, 'error');
      if (!stillSelected()) return;
      const retry = el('button', { type: 'button', class: 'secondary', text: '선택한 요청 다시 조회' });
      retry.addEventListener('click', () => {
        if (!stillSelected()) return;
        $('traceState').setAttribute('tabindex', '-1');
        $('traceState').setAttribute('aria-live', 'polite');
        loadTrace();
        $('traceState').focus();
      });
      $('traceView').append(retry);
    }
  }
  function renderTrace(data) {
    $('traceTitle').textContent = 'Trace ' + data.traceId.slice(0, 12);
    const holder = $('traceView');
    holder.replaceChildren();
    const explanation = data.status === 'MISMATCH'
      ? '선택한 빌드와 실행 기록이 달라요. 메서드를 연결하지 않았어요.'
      : data.status === 'OBSERVED' ? '수집된 실행 구간과 부모 관계예요.'
      : data.status === 'PARTIAL' ? '부분 수집 · 미해결 정보와 수집 범위를 함께 확인해주세요.'
      : reasonText([data.reason || 'NO_MATCHING_SPANS']);
    $('traceState').className = 'state';
    $('traceState').replaceChildren(
      el('span', { class: 'status ' + String(data.status).toLowerCase(), text: data.status }),
      document.createTextNode(' ' + explanation));
    const rejectionReasons = (data.rejected || []).map(item => item.reason);
    if (data.status === 'MISMATCH') {
      holder.append(el('div', { class: 'notice bad', text: '거부한 실행 구간 ' +
        (data.rejected || []).length + '개 · ' + reasonText(rejectionReasons) }));
      return;
    }
    const spans = data.spans || [], byParent = new Map(), ids = new Set(spans.map(span => span.spanId));
    const windows = spans.map(interval).filter(Boolean);
    const min = windows.reduce((value, window) => value == null || window.start < value ? window.start : value, null);
    const max = windows.reduce((value, window) => value == null || window.end > value ? window.end : value, null);
    const range = min == null || max - min > BigInt(Number.MAX_SAFE_INTEGER) ? null : Number(max - min);
    if (range != null) holder.append(el('p', { class: 'helper', text:
      '수집된 구간의 시간 범위 ' + (range / 1e6).toFixed(2) + ' ms · 막대의 겹침은 시간 중첩을 나타내요.' }));
    for (const span of spans) {
      if (span.parentSpanId && ids.has(span.parentSpanId)) {
        if (!byParent.has(span.parentSpanId)) byParent.set(span.parentSpanId, []);
        byParent.get(span.parentSpanId).push(span);
      }
    }
    const children = new Set([...byParent.values()].flat().map(span => span.spanId)), seen = new Set();
    const displayed = [];
    function draw(span, depth = 0) {
      if (seen.has(span.spanId)) {
        holder.append(el('div', { class: 'notice', text: '순환·중복 부모 관계 · ' + span.spanId }));
        return;
      }
      seen.add(span.spanId);
      const row = el('article', { class: 'trace-row' + (span.error ? ' error' : '') });
      row.style.marginLeft = Math.min(depth, 6) * 12 + 'px';
      const label = span.class && span.method
        ? simpleClass(span.class) + '.' + span.method : '프레임워크 구간 · 메서드 식별 없음';
      const time = interval(span);
      row.append(el('strong', { text: label }), el('p', { text:
        (time ? time.duration.toFixed(2) + ' ms' : '시간 정보 없음') +
        (span.error ? ' · 오류' : '') + ' · span ' + span.spanId }));
      if (time && range != null) {
        const timing = el('div', { class: 'span-timing', role: 'img', 'aria-label': '수집 범위 내 실행 시간' });
        const bar = el('span', { class: 'time-bar' });
        bar.style.marginLeft = (range ? Number(time.start - min) / range * 100 : 0) + '%';
        bar.style.width = (range ? Number(time.end - time.start) / range * 100 : 100) + '%';
        timing.append(bar);
        row.append(timing);
      }
      const candidates = Array.isArray(span.symbolCandidates) ? span.symbolCandidates : [];
      if (span.class && span.method) {
        const method = traceMethod(data, span, state);
        if (method) {
          row.append(el('p', { text: '클래스와 이름이 일치하는 후보가 하나라서 메서드 서명을 추론했어요.' }));
          const jump = el('button', { type: 'button', class: 'secondary', text: '정적 호출 후보 보기',
            'aria-label': label + ' 정적 호출 후보 보기' });
          jump.addEventListener('click', () => {
            if (!jump.isConnected || !traceMethod(data, span, state)) return;
            navigation.clear();
            clearTimeout(methodTimer);
            selectTab(tabs.find(tab => tab.dataset.tab === 'static'));
            selectMethod(method);
            const title = $('graphTitle');
            title.textContent += ' · 실행 구간에서 추론한 서명';
            title.tabIndex = -1;
            title.focus();
          });
          row.append(jump);
        } else {
          row.append(el('p', { class: 'error-text', text: '메서드 확인 불가' +
            (Array.isArray(span.symbolCandidates) ? ' · 후보 ' + candidates.length + '개' : ' · 후보 정보 없음') }));
          if (candidates.length > 1)
            row.append(el('p', { text: candidates.filter(candidate => candidate?.name &&
              typeof candidate.descriptor === 'string').map(candidate =>
              candidate.name + readableDescriptor(candidate.descriptor)).join(' / ') }));
        }
      }
      const details = el('details', { class: 'span-details' }, [
        el('summary', { text: '메서드 식별·문맥 상세' }),
        el('p', { text: (span.class || '클래스 없음') + '#' + (span.method || '메서드 없음') }),
        el('p', { text: 'span ' + span.spanId + ' · 부모 ' + (span.parentSpanId || '없음') })
      ]);
      for (const candidate of candidates.filter(Boolean))
        details.append(el('code', { text: fullSymbol([candidate.module, candidate.class, candidate.name, candidate.descriptor]) }));
      for (const link of span.links || [])
        details.append(el('p', { text: '문맥 링크 · Trace ' + link.traceId + ' / span ' + link.spanId }));
      row.append(details);
      displayed.push({ span, row, details });
      holder.append(row);
      for (const child of byParent.get(span.spanId) || []) draw(child, depth + 1);
    }
    spans.filter(span => !children.has(span.spanId)).forEach(span => draw(span));
    spans.filter(span => !seen.has(span.spanId)).forEach(span => draw(span));
    const parents = traceParents(data, state, displayed);
    const ancestors = traceAncestors(parents, displayed);
    const direct = traceChildren(parents, displayed);
    const siblings = traceSiblings(direct);
    const navigation = traceNavigation(data, state,
      el('button', { type: 'button', class: 'secondary', text: '출발 구간으로 돌아가기' }));
    function jumpButton(target, text, origin) {
      const jump = el('button', { type: 'button', class: 'secondary', text });
      jump.addEventListener('click', () => {
        if (jump.isConnected) navigation.move(target, origin);
      });
      return jump;
    }
    for (const { span, row, details } of displayed) {
      const parent = parents.get(span);
      if (parent) details.append(jumpButton(parent, '부모 구간으로 이동', row));
      const ancestor = ancestors.get(span);
      if (ancestor) details.append(jumpButton(ancestor, '확인된 최상위 구간으로 이동', row));
      const adjacent = siblings.get(span);
      if (adjacent?.previous) details.append(jumpButton(adjacent.previous.row, '같은 부모의 이전 구간으로 이동'));
      if (adjacent?.next) details.append(jumpButton(adjacent.next.row, '같은 부모의 다음 구간으로 이동'));
      const targets = direct.get(row);
      if (!targets) continue;
      const { target, ties, excluded } = longestChild(targets);
      let summary = '표시된 직계 자식 구간 ' + targets.length + '개';
      if (excluded) summary += ' · 시간 정보가 불확실해 ' + excluded + '개를 비교에서 제외했어요.';
      if (target && ties > 1) summary += ' · 최장 시간 동률 ' + ties + '개 중 화면에서 첫 번째 구간으로 이동해요.';
      details.append(el('p', { text: summary }));
      if (target) details.append(jumpButton(target, '가장 오래 걸린 자식으로 이동'));
      const failures = errorChildren(targets);
      const toggle = el('button', { type: 'button', class: 'secondary', text: '오류가 기록된 자식만 보기' });
      const count = el('p', { class: 'helper', role: 'status' });
      const list = el('div');
      const order = el('button', { type: 'button', class: 'secondary' });
      const timing = el('button', { type: 'button', class: 'secondary' });
      details.append(toggle);
      if (excluded) details.append(timing);
      if (targets.length > 1 && excluded < targets.length) details.append(order);
      const field = el('select', { 'aria-label': '직계 자식 검색 기준' }, [
        el('option', { value: 'spanId', text: '구간 식별자' }),
        el('option', { value: 'method', text: '메서드 이름' })
      ]);
      const search = el('input', { type: 'search', autocomplete: 'off', size: '14' });
      const clear = el('button', { type: 'button', class: 'secondary', text: '검색 해제' });
      if (targets.length > 1) {
        const caption = el('span', { text: '직계 자식 구간 식별자 검색' });
        details.append(field, el('label', {}, [caption, search]), clear);
        field.addEventListener('change', () => {
          caption.textContent = '직계 자식 ' + field.selectedOptions[0].textContent + ' 검색';
          showChildren();
        });
        search.addEventListener('input', () => showChildren());
        clear.addEventListener('click', () => {
          search.value = '';
          search.focus();
          showChildren();
        });
      }
      const previous = el('button', { type: 'button', class: 'secondary', text: '이전 자식 목록' });
      const next = el('button', { type: 'button', class: 'secondary', text: '다음 자식 목록' });
      details.append(count, previous, next, list);
      let errorsOnly = false, untimedOnly = false, byDuration = false, page = 0;
      function turnPage(step) {
        showChildren(page + step);
        list.firstElementChild.focus();
      }
      previous.addEventListener('click', () => turnPage(-1));
      next.addEventListener('click', () => turnPage(1));
      function showChildren(index = 0) {
        page = index;
        const matches = searchChildren(errorsOnly ? failures : targets, search.value, field.value);
        const visible = untimedOnly ? untimedChildren(matches) : matches;
        clear.disabled = !search.value;
        order.textContent = byDuration ? '원래 순서로 보기' : '소요 시간이 긴 순으로 보기';
        timing.textContent = untimedOnly ? '시간 필터 해제' : '시간을 확인할 수 없는 자식만 보기';
        toggle.textContent = errorsOnly ? (untimedOnly || search.value.trim() ? '오류 필터 해제' : '직계 자식 전체 보기')
          : '오류가 기록된 자식만 보기';
        const scope = untimedOnly
          ? (errorsOnly ? '오류가 기록되고 시간을 확인할 수 없는 자식' : '시간을 확인할 수 없는 자식')
          : (errorsOnly ? '오류가 기록된 자식' : '직계 자식 전체');
        count.textContent = scope + (untimedOnly && !visible.length ? ' · 조건에 맞는 구간이 없어요.'
          : untimedOnly ? ' ' + visible.length + '개 표시' : search.value.trim()
          ? (visible.length ? ' 중 검색 결과 ' + visible.length + '개' : ' 중 검색 조건에 맞는 구간이 없어요.')
          : ' 표시') +
          ' · 전체 자식 중 오류 기록 ' + failures.length + '개' +
          (byDuration ? ' · 소요 시간이 긴 순서' : '') +
          (byDuration && visible.some(child => childNanos(child.span) === null)
            ? ' · 시간을 확인할 수 없는 구간은 뒤에 표시해요.' : '') +
          (errorsOnly && !failures.length ? ' · 오류 기록이 없어도 성공 여부는 알 수 없어요.' : '');
        const ordered = byDuration ? orderChildren(visible) : visible;
        const { items, pages } = childPage(ordered, page);
        previous.hidden = next.hidden = pages <= 1;
        previous.disabled = page === 0;
        next.disabled = page + 1 >= pages;
        if (pages > 1) count.textContent += ' · 총 ' + pages + '쪽 중 ' + (page + 1) + '쪽';
        list.replaceChildren(...items.map(child => {
          const jump = jumpButton(child.row, '자식으로 이동 · ' + child.span.spanId +
            ' · ' + child.row.firstChild.textContent + ' · ' + childDuration(child.span) +
            (child.span.error === true ? ' · 오류' : ''));
          jump.style.maxWidth = '100%';
          jump.style.whiteSpace = 'normal';
          return jump;
        }));
      }
      timing.addEventListener('click', () => {
        untimedOnly = !untimedOnly;
        showChildren();
      });
      order.addEventListener('click', () => {
        byDuration = !byDuration;
        showChildren();
      });
      toggle.addEventListener('click', () => {
        errorsOnly = !errorsOnly;
        showChildren();
      });
      showChildren();
    }
    const errors = traceErrors(data, state, displayed);
    if (errors === null) {
      if (displayed.length) holder.prepend(el('p', { class: 'notice bad',
        text: '요청과 빌드 정보를 대조할 수 없어 오류 이동을 사용할 수 없어요.' }));
    } else if (!errors.length) {
      holder.prepend(el('p', { class: 'helper', text: '표시된 오류 구간 0개 · 요청의 성공 여부는 알 수 없어요.' }));
    } else {
      const summary = el('p', { class: 'helper', role: 'status',
        text: '표시된 오류 구간 ' + errors.length + '개 · 오류 구간에서 ← → 키로 이동하세요.' });
      const controls = el('div', {}, [summary]);
      let position = -1;
      function move(step) {
        navigation.clear();
        position = errorIndex(position, step, errors.length);
        summary.textContent = '표시된 오류 구간 ' + errors.length + '개 중 ' + (position + 1) + '번째 · ← → 키로 이동';
        errors[position].focus();
        errors[position].scrollIntoView({ block: 'center' });
      }
      for (const step of [-1, 1]) {
        const button = el('button', { type: 'button', class: 'secondary', text: step < 0 ? '이전 오류' : '다음 오류' });
        button.addEventListener('click', () => move(step));
        controls.append(button);
      }
      errors.forEach((row, index) => {
        row.tabIndex = -1;
        row.setAttribute('aria-label', '오류 구간 ' + (index + 1) + ' / ' + errors.length + ' · ' + row.firstChild.textContent);
        row.addEventListener('keydown', event => {
          if (event.target !== row || event.altKey || event.ctrlKey || event.metaKey ||
              !['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
          event.preventDefault();
          position = index;
          move(event.key === 'ArrowLeft' ? -1 : 1);
        });
      });
      holder.prepend(controls);
    }
    for (const edge of (data.edges || []).filter(edge => edge.parentState === 'external-or-not-collected'))
      holder.append(el('div', { class: 'trace-row external', text: '부모 미수집 · ' +
        edge.parentSpanId + ' → ' + edge.childSpanId + ' (부모 span은 추가하지 않았어요)' }));
    const messages = [...(data.collectionReasons || []), ...rejectionReasons, ...(data.reason ? [data.reason] : [])];
    if (messages.length) holder.append(el('div', { class: 'notice', text: reasonText(messages) }));
    holder.append(el('p', { class: 'helper',
      text: '부모·문맥 링크는 동기 코드 호출의 증거가 아니에요. 기록이 없다는 사실만으로 미실행을 단정할 수 없어요.' }));
  }
  document.addEventListener('open-linked-trace', ({detail}) => {
    if (!state.linkedSource || state.linkedSource !== detail.generation ||
        state.mode !== 'local-read-only') return;
    traceFilter.value = '';
    state.traceId = detail.traceId;
    selectTab(tabs.find(tab => tab.dataset.tab === 'trace'));
    selectSnapshot(detail.ref);
  });
  document.addEventListener('live-traces-changed', () => {
    if (state.mode !== 'local-read-only') return;
    loadSnapshots(true);
    if (state.ready) {
      if (!$('methodTraceResults').hidden) loadMethodTraces();
      loadTraces('first');
      if (state.traceId) loadTrace(true);
    }
  });
  $('snapshotFilter').addEventListener('input', renderSnapshots);
  $('refreshSnapshots').addEventListener('click', () => state.mode ? loadSnapshots(true) : location.reload());
  $('moreSnapshots').addEventListener('click', () => loadSnapshots());
  $('analyzer').addEventListener('change', event => {
    state.analyzer = event.target.value;
    $('inventorySummary').textContent = '';
    loadMethods(true);
    // Identity is immutable; update only the selected analyzer's summary.
    const ref = state.ref, selected = state.snapshots.find(item =>
      item.ref.run_id === ref?.run_id && item.ref.index_sha256 === ref?.index_sha256);
    if (selected) identityRows(selected);
  });
  $('methodSearch').addEventListener('input', () => {
    clearTimeout(methodTimer);
    clearMethods('검색 조건을 적용하는 중…');
    methodTimer = setTimeout(() => loadMethods(true), 280);
  });
  $('moreMethods').addEventListener('click', () => loadMethods());
  $('depth').addEventListener('change', loadGraph);
  $('focusRoot').addEventListener('click', () => { if (state.inspected) selectMethod(state.inspected); });
  $('findMethodTraces').addEventListener('click', () => {
    if (!state.methodTraceBusy) loadMethodTraces();
  });
  $('moreMethodTraces').addEventListener('click', () => loadMethodTraces(true));
  $('zoomIn').addEventListener('click', () => { state.graphScale = Math.min(5, state.graphScale * 1.3); transformGraph(); });
  $('zoomOut').addEventListener('click', () => { state.graphScale = Math.max(0.3, state.graphScale / 1.3); transformGraph(); });
  $('zoomFit').addEventListener('click', fitGraph);
  $('zoomRoot').addEventListener('click', focusGraph);
  $('traceListState').setAttribute('role', 'status');
  $('refreshTraces').addEventListener('click', async () => {
    await loadTraces('first');
    if (state.traceId) loadTrace();
  });
  const tabs = [...document.querySelectorAll('.tab')];
  function selectTab(button) {
    for (const tab of tabs) { tab.classList.toggle('active', tab === button); tab.setAttribute('aria-selected', String(tab === button)); }
    $('staticPane').hidden = button.dataset.tab !== 'static';
    $('tracePane').hidden = button.dataset.tab !== 'trace';
  }
  tabs.forEach((button, index) => {
    button.addEventListener('click', () => selectTab(button));
    button.addEventListener('keydown', event => {
      if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        event.preventDefault();
        const next = tabs[(index + (event.key === 'ArrowLeft' ? tabs.length - 1 : 1)) % tabs.length];
        next.focus();
        selectTab(next);
      }
    });
  });
  let drag;
  $('graphSvg').addEventListener('pointerdown', event => {
    if (event.target.closest('.node') || !event.isPrimary) return;
    drag = { x: event.clientX, y: event.clientY, center: [...state.graphCenter] };
    $('graphSvg').setPointerCapture(event.pointerId);
  });
  $('graphSvg').addEventListener('pointermove', event => {
    if (!drag) return;
    const ctm = $('graphSvg').getScreenCTM();
    if (!ctm) return;
    state.graphCenter = [
      drag.center[0] - (event.clientX - drag.x) / ctm.a,
      drag.center[1] - (event.clientY - drag.y) / ctm.d
    ];
    transformGraph();
  });
  for (const event of ['pointerup', 'pointercancel', 'lostpointercapture'])
    $('graphSvg').addEventListener(event, () => { drag = null; });
  let graphWidth = 0;
  new ResizeObserver(entries => {
    const width = entries[0].contentRect.width;
    if (width > 0 && Math.abs(width - graphWidth) > 1) {
      graphWidth = width;
      focusGraph();
    }
  }).observe($('graphViewport'));
  loadContext();
})();
