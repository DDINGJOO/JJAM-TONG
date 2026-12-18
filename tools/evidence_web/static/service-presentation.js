(function (root) {
  'use strict';
  const roles = ['business', 'management', 'internal', 'unknown'];
  function metadata(route) {
    const value = route.apiPresentation || {};
    return {role: roles.includes(value.role) ? value.role : 'unknown',
      provenance: value.provenance || {state: 'NOT_CONFIGURED', reason: 'API_DISPLAY_METADATA_NOT_CONFIGURED'}};
  }
  function view(items, role = 'all') {
    const counts = {business: 0, management: 0, internal: 0, unknown: 0};
    items.forEach(item => { counts[metadata(item).role] += 1; });
    const selected = role === 'all' || roles.includes(role) ? role : 'all';
    const rank = {business: 0, unknown: 1, internal: 2, management: 3};
    // Human ordering uses declarations; raw inventory and unknowns survive.
    const shown = items.map((item, index) => ({item, index}))
      .filter(({item}) => selected === 'all' || metadata(item).role === selected)
      .sort((a, b) => rank[metadata(a.item).role] - rank[metadata(b.item).role] || a.index - b.index)
      .map(({item}) => item);
    return {shown, counts, role: selected, hidden: items.length - shown.length};
  }
  function endpointInventoryStatus(items, options = {}) {
    const presentation = view(items, options.role);
    const rawTotal = Number.isInteger(options.rawTotal) && options.rawTotal >= 0 ? options.rawTotal : items.length;
    const hasMore = !!options.hasMore;
    const loadedCount = items.length;
    const visibleCount = presentation.shown.length;
    const roleCounts = presentation.counts;
    const scope = 'LOADED_ITEMS';
    const loadingScope = '전체 API '+rawTotal+'개 중 현재 '+loadedCount+'개를 불러왔습니다.';
    const emptyFilter = presentation.role !== 'all' && visibleCount === 0;
    const message = !loadedCount && rawTotal === 0 && !hasMore
      ? '표시할 API가 없습니다.'
      : emptyFilter
        ? loadingScope+' 현재 불러온 범위에는 '+presentation.role+' API가 없습니다.'+(hasMore?' 더 보기를 사용하면 다음 페이지를 확인합니다.':' 이 결과는 현재 불러온 범위만 나타냅니다.')
        : loadingScope+' 현재 불러온 범위에서 '+visibleCount+'개를 표시합니다.';
    return {rawTotal, loadedCount, visibleCount, hiddenCount: presentation.hidden, role: presentation.role,
      roleCounts, hasMore, scope, shown: presentation.shown, emptyFilter, message};
  }
  function evidenceState(statuses) {
    const values = statuses.filter(Boolean);
    if (!values.length) return 'unknown';
    if (values.some(x => !['MATCHED', 'NOT_CONFIGURED'].includes(x))) return 'attention';
    return values.every(x => x === 'NOT_CONFIGURED') ? 'not-configured' : 'available';
  }
  function collectionHealth(data) {
    const labels = {RECENT: '수집기 응답 확인', STALE: '수집기 응답 지연·중단 가능', FAILED: '수집 시도 실패',
      UNKNOWN: '수집 상태 미확인', UNAVAILABLE: '수집 상태 조회 불가'};
    const phases = {RUNNING: '진행 중', FAILED: '실패', CURRENT: '최신 구간 확인', PARTIAL: '부분 처리'};
    const failureCauses = {SOURCE_CONTAINER_UNAVAILABLE: '구성된 원본 컨테이너를 사용할 수 없음',
      RAW_RETENTION_LIMIT: '원시 로그 보관 한도로 쓰기 거부', UNCLASSIFIED_FAILURE: '분류되지 않은 수집 실패'};
    const retentionLabels = {AVAILABLE: '여유 있음', NEAR_LIMIT: '상한 임박', AT_LIMIT: '상한 도달'};
    function own(value, key) {
      return object(value) && Object.prototype.hasOwnProperty.call(value, key);
    }
    function label(value, key, labels, fallback) {
      return own(value, key) && typeof value[key] === 'string' && Object.prototype.hasOwnProperty.call(labels, value[key])
        ? labels[value[key]] : fallback;
    }
    function has(value, key, expected) {
      return own(value, key) && value[key] === expected;
    }
    function integrityUnverified(item) {
      return !own(item, 'integrity') || !object(item.integrity) || !has(item.integrity, 'status', 'UNKNOWN');
    }
    function failureCause(item) {
      if (!has(item, 'lastStatus', 'FAILED')) return '해당 없음';
      return label(item, 'failureReason', failureCauses, '분류되지 않은 수집 실패');
    }
    function retentionView(item) {
      const unknown = {text: '원시 로그 보관량 미확인', warning: false};
      const retention = own(item, 'retention') ? item.retention : null;
      const state = label(retention, 'status', retentionLabels, null);
      if (!state || !['usedBytes', 'limitBytes', 'remainingBytes', 'warningRemainingBytes'].every(key =>
        own(retention, key) && Number.isSafeInteger(retention[key]) && retention[key] >= 0)
        || !retention.limitBytes || !retention.warningRemainingBytes
        || retention.remainingBytes !== Math.max(0, retention.limitBytes - retention.usedBytes)
        || !own(retention, 'observedAt') || typeof retention.observedAt !== 'string'
        || !Number.isFinite(Date.parse(retention.observedAt))) return unknown;
      const expected = retention.remainingBytes === 0 ? 'AT_LIMIT'
        : retention.remainingBytes <= retention.warningRemainingBytes ? 'NEAR_LIMIT' : 'AVAILABLE';
      if (retention.status !== expected) return unknown;
      const observedAt = new Date(retention.observedAt).toLocaleString('ko-KR');
      const bytes = value => value.toLocaleString('ko-KR')+' B';
      return {text: '원시 로그 보관 '+state+' · '+bytes(retention.usedBytes)+' / '+bytes(retention.limitBytes)
          +' · 남은 '+bytes(retention.remainingBytes)+' · 측정 '+observedAt, warning: expected !== 'AVAILABLE'};
    }
    const validResponse = object(data) && own(data, 'modules') && Array.isArray(data.modules)
      && data.modules.every(object);
    const rawModules = validResponse ? data.modules : [];
    const modules = rawModules.filter(object);
    const statusKnown = own(data, 'status') && typeof data.status === 'string' && Object.prototype.hasOwnProperty.call(labels, data.status);
    const unverified = modules.filter(integrityUnverified);
    const partial = modules.some(item => has(item, 'coverage', 'PARTIAL'));
    const retention = modules.map(retentionView);
    const nearLimit = retention.filter(item => item.warning).length;
    const text = 'Trace '+(validResponse ? label(data, 'status', labels, '수집 상태 미확인') : '수집 상태 미확인')
      +(unverified.length ? ' · 과거 입력 무결성 미확인 '+unverified.length+'개 모듈 · 별도 재검증 필요'
        : partial ? ' · 과거 수집 범위·입력의 부분 상태 있음' : '')
      +(nearLimit ? ' · 원시 로그 보관 한도 확인 '+nearLimit+'개 모듈' : '')+' · 빌드 일치 여부와 별개';
    return {text, warning: !validResponse || !statusKnown || rawModules.length !== modules.length || unverified.length > 0
        || nearLimit > 0 || ['STALE', 'FAILED', 'UNAVAILABLE'].some(status => has(data, 'status', status)),
      details: modules.map((item, index) => ({module: own(item, 'module') && typeof item.module === 'string' ? item.module : '모듈 식별자 미확인',
        text: '현재 health '+label(item, 'health', labels, '수집 상태 미확인')
          +' · 마지막 수집 단계 '+label(item, 'lastStatus', phases, '미확인')
          +' · 실패 원인 '+failureCause(item)
          +' · '+retention[index].text
          +' · '+(integrityUnverified(item) ? '과거 입력 무결성 미확인' : '입력 무결성 독립 검증 없음')
          +' · 영향 시작 미확인 · 이전 관측 커서 '+(own(item.integrity, 'priorObservationUntil') && typeof item.integrity.priorObservationUntil === 'string' ? item.integrity.priorObservationUntil : '미확인')
          +' · 현재 reader '+(has(item.reader, 'status', 'DECLARED') && own(item.reader, 'contract') && typeof item.reader.contract === 'string' ? item.reader.contract : '미확인')
          +' · 선언된 출처 '+(own(item.source, 'sourceId') && typeof item.source.sourceId === 'string' ? item.source.sourceId : '미확인')
          +' · 선언된 분석본 '+(object(item.source) && object(item.source.snapshot) && own(item.source.snapshot, 'runId') && typeof item.source.snapshot.runId === 'string' ? item.source.snapshot.runId : '미확인')+' · 출처 인증 별도 확인 필요'}))};
  }
  function linkedRuntimeModules(context, snapshotVersion) {
    return new Set((context && Array.isArray(context.bindings) ? context.bindings : [])
      .filter(binding => binding && binding.availability === 'LINKED'
        && binding.snapshotVersion === snapshotVersion
        && binding.buildIdentity && typeof binding.buildIdentity.module === 'string'
        && binding.buildIdentity.module.trim())
      .map(binding => binding.buildIdentity.module));
  }
  // This is presentation preference only: it never states that a route was observed.
  // Explicit filters are applied first; an unverified binding never changes the default.
  function initialEndpointSelection(items, context, options = {}) {
    const snapshotVersion = options.snapshotVersion === 'baseline' ? 'baseline' : 'current';
    const presentation = view(items, options.role);
    const linkedModules = linkedRuntimeModules(context, snapshotVersion);
    const linked = presentation.shown.find(item => metadata(item).role === 'business'
      && item.snapshotVersion === snapshotVersion && linkedModules.has(item.module));
    return {item: linked || presentation.shown[0] || null,
      reason: linked ? 'VERIFIED_RUNTIME_MODULE' : 'EXPLICIT_PRESENTATION_DEFAULT',
      linkedModules: [...linkedModules]};
  }
  const integrityStatuses = new Set(['AVAILABLE', 'NOT_CONFIGURED', 'NOT_FOUND', 'UNAVAILABLE', 'UNSUPPORTED', 'UNRESOLVED']);
  const integrityResults = new Set(['MATCHED_INPUTS', 'MISMATCH', 'PARTIAL_INPUTS', 'UNAVAILABLE_INPUTS', 'INVALID_COMPARISON']);
  const integrityPolicy = {mode: 'READ_ONLY_COMPARISON', automaticAdoption: false, originalsPreserved: true,
    historicalIntegrity: 'UNVERIFIED', sourceAuthentication: 'NOT_INDEPENDENTLY_AUTHENTICATED'};
  function object(value) { return value && typeof value === 'object' && !Array.isArray(value); }
  function exactKeys(value, keys) { return object(value) && keys.every(key => Object.prototype.hasOwnProperty.call(value, key)); }
  function integrityScope(value) {
    return exactKeys(value, ['tenant', 'sourceId', 'snapshot']) && typeof value.tenant === 'string' && !!value.tenant
      && typeof value.sourceId === 'string' && !!value.sourceId && exactKeys(value.snapshot, ['runId', 'indexSha256'])
      && typeof value.snapshot.runId === 'string' && !!value.snapshot.runId && /^[0-9a-f]{64}$/.test(value.snapshot.indexSha256);
  }
  function traceIntegrityView(data, expectedTraceId) {
    if (!object(data) || data.schema !== 'jjamtong.trace-integrity-query.v1' || !integrityStatuses.has(data.status)
      || !/^[0-9a-f]{32}$/.test(expectedTraceId) || /^0{32}$/.test(expectedTraceId) || data.selectedTraceId !== expectedTraceId
      || !Array.isArray(data.reports) || data.reports.length > 32
      || (data.scope != null && !integrityScope(data.scope)) || (data.status !== 'UNRESOLVED' && !integrityScope(data.scope))) {
      return {valid: false, reason: '비교 응답의 선택 Trace 또는 범위 형식을 확인할 수 없습니다.'};
    }
    if (!object(data.policy) || Object.keys(integrityPolicy).some(key => data.policy[key] !== integrityPolicy[key])) {
      return {valid: false, reason: '읽기 전용 비교 정책을 확인할 수 없습니다.'};
    }
    if ((data.status === 'AVAILABLE') !== (data.reports.length > 0)) return {valid: false, reason: '보고서 가용 상태와 목록이 일치하지 않습니다.'};
    const reports = data.reports.map(report => {
      if (!object(report) || typeof report.id !== 'string' || typeof report.sha256 !== 'string'
        || !/^[0-9a-f]{64}$/.test(report.sha256) || report.comparisonVersion !== 'trace-integrity-v2' || !integrityResults.has(report.result)
        || !exactKeys(report.selection, ['kind', 'traceId']) || report.selection.kind !== 'TRACE_ID' || report.selection.traceId !== expectedTraceId
        || !exactKeys(report.provenance, ['original', 'candidate']) || !exactKeys(report.inputs, ['original', 'candidate'])
        || !exactKeys(report.counts, ['missing', 'added', 'changed', 'duplicateCountChanged'])
        || !exactKeys(report.selectedSpanCounts, ['original', 'candidate']) || !Array.isArray(report.reasons)) return null;
      if (![report.counts.missing, report.counts.added, report.counts.changed, report.counts.duplicateCountChanged,
        report.selectedSpanCounts.original, report.selectedSpanCounts.candidate].every(value => Number.isSafeInteger(value) && value >= 0)
        || !report.reasons.every(reason => typeof reason === 'string')) return null;
      for (const side of ['original', 'candidate']) {
        const source=report.provenance[side], input=report.inputs[side];
        if (!integrityScope(source) || source.tenant !== data.scope.tenant || source.sourceId !== data.scope.sourceId
          || source.snapshot.runId !== data.scope.snapshot.runId || source.snapshot.indexSha256 !== data.scope.snapshot.indexSha256
          || typeof source.generation !== 'string' || !source.generation || !exactKeys(source.window,['from','to'])
          || typeof source.window.from !== 'string' || typeof source.window.to !== 'string'
          || !exactKeys(input,['contentSha256','observedBytes','contentComplete']) || !/^[0-9a-f]{64}$/.test(input.contentSha256)
          || !Number.isSafeInteger(input.observedBytes) || input.observedBytes < 0 || typeof input.contentComplete !== 'boolean') return null;
      }
      const old=report.selectedSpanCounts.original, fresh=report.selectedSpanCounts.candidate, counts=report.counts;
      if (counts.missing > old || counts.added > fresh || old-counts.missing !== fresh-counts.added
        || counts.changed > old-counts.missing || counts.duplicateCountChanged > old-counts.missing) return null;
      if (['MATCHED_INPUTS','MISMATCH'].includes(report.result)
        && (!old || !fresh || report.reasons.length || !report.inputs.original.contentComplete || !report.inputs.candidate.contentComplete
          || !report.inputs.original.observedBytes || !report.inputs.candidate.observedBytes
          || (report.result === 'MATCHED_INPUTS') !== Object.values(counts).every(count => count === 0))) return null;
      return report;
    });
    if (reports.some(report => !report)) return {valid: false, reason: '비교 보고서의 결과·건수 형식을 확인할 수 없습니다.'};
    return {valid: true, status: data.status, scope: data.scope || null, reports, policy: data.policy};
  }
  function integrityRequestState() {
    let revision = 0, key = '';
    return {begin(nextKey) { revision += 1; key = nextKey; return revision; },
      current(candidate, candidateKey) { return revision === candidate && key === candidateKey; },
      clear() { revision += 1; key = ''; }};
  }
  const api = {metadata, view, endpointInventoryStatus, evidenceState, collectionHealth, linkedRuntimeModules, initialEndpointSelection,
    traceIntegrityView, integrityRequestState};
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.JjamPresentation = api;
})(typeof globalThis === 'object' ? globalThis : this);
