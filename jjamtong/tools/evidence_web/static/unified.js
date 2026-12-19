/* The source generation and recorded build references are independent. */
(() => {
  'use strict';
  const initial = {kind:'endpoints', version:'current', q:'', offset:0};
  function restore(entry, summary) {
    const empty = {list:{...initial}, selection:null};
    if (!entry || entry.generation !== summary.generation) return empty;
    const {kind, version, q, offset, selection} = entry;
    const previous = summary.comparison.availability === 'AVAILABLE';
    if (!['endpoints','methods'].includes(kind) ||
        !(version === 'current' || (previous && version === 'baseline')) ||
        typeof q !== 'string' || q.length > 150 ||
        !Number.isInteger(offset) || offset < 0 || offset > 100000) return empty;
    if (selection !== null && (!selection || typeof selection.id !== 'string' || !selection.id ||
        !(selection.version === version || (previous && kind === 'endpoints' &&
          version === 'current' && selection.version === 'baseline')))) return empty;
    return {list:{kind, version, q, offset}, selection};
  }
  function selectedRow(items, selection) {
    if (!selection) return null;
    const matches = items.filter(i => i.version === selection.version && i.id === selection.id);
    return matches.length === 1 ? matches[0] : null;
  }
  function callTarget(methods, id) {
    if (typeof id !== 'string' || !id.trim()) return null;
    const matches = methods.filter(m => m.id === id);
    return matches.length === 1 ? matches[0] : null;
  }
  // Each selection owns its section and its previous set of Trace buttons.
  function matchingSpanLabel({traceId, spanCount}, counts) {
    if (!Number.isSafeInteger(spanCount) || spanCount <= 0) return '일치 구간 수와 오류 수 미확인';
    const errorCount = counts && typeof counts === 'object' && !Array.isArray(counts) &&
      Object.prototype.hasOwnProperty.call(counts, traceId) ? counts[traceId] : null;
    const known = Number.isSafeInteger(errorCount) && errorCount >= 0 && errorCount <= spanCount;
    return '일치 구간 ' + fmt(spanCount) + '개 중 오류 ' + (known ? fmt(errorCount) + '개' : '미확인');
  }
  function runtimeRenderer(section) {
    let previous = [];
    return (ref, children, buttons) => {
      const doc = section.ownerDocument;
      const active = doc.activeElement;
      const before = previous.find(entry => entry.button === active);
      const next = buttons.map(entry => ({...entry, ref}));
      previous = next;
      section.replaceChildren(...children);
      if (typeof before?.id !== 'string' || !before.id.trim() || !ref?.run_id || !ref.index_sha256 ||
          before.ref?.run_id !== ref.run_id || before.ref.index_sha256 !== ref.index_sha256 ||
          doc.activeElement !== doc.body) return;
      const matches = next.filter(entry => entry.id === before.id);
      if (matches.length === 1) matches[0].button.focus({preventScroll:true});
    };
  }
  const fmt = value => Number.isFinite(value) ? value.toLocaleString('ko-KR') : '미확인';
  const {
    flowLimit, digestValid, countValid, requireFlow, fields, sha256, gaps, relationLines,
    canonical, fingerprint, checkHistory, id, changeSet, readImpact, readTimeline, orderedEvents,
    comparisonChoices
  } = typeof module !== 'undefined' && module.exports
    ? require('./flow-evidence.js') : globalThis.JjamFlowEvidence;

  // The recorded summary has no request identity. Never borrow the example's trace.
  function assetDrilldown(evidence, incidents, validity, delta, owners, peers) {
    const a = evidence.actual;
    const group = peers ? evidence.parallel.pm_core_incident_shared_impact :
      owners ? evidence.parallel.pm_core_incident_asset_owners :
      delta ? evidence.parallel.pm_core_incident_knowledge_delta :
      validity ? evidence.parallel.pm_core_incident_asset_validity :
      incidents ? evidence.parallel.pm_core_asset_incidents : evidence.parallel.pm_core_asset_references;
    fields(a,'collectionSha256 joinSha256 requests spans status storeSha256');
    requireFlow([a.collectionSha256,a.joinSha256,a.storeSha256].every(digestValid) &&
      countValid(a.requests) && a.requests <= 512 && countValid(a.spans) && a.spans >= a.requests &&
      (a.requests ? ['matched','partial'] : ['unresolved','mismatch']).includes(a.status) &&
      (a.requests || !a.spans));
    fields(group,incidents ? 'access actual empty gap synthetic' : 'access actual synthetic');
    fields(group.actual,'origin reason status');
    fields(group.access,'origin status');
    requireFlow(group.actual.origin === 'recorded' && group.actual.status === 'unknown' &&
      group.actual.reason === 'missing_scope' && group.access.origin === 'synthetic' &&
      group.access.status === 'restricted');
    const row = group.synthetic;
    requireFlow(row.origin === 'synthetic');
    const recorded = {requests:a.requests,spans:a.spans,status:a.status,join:a.joinSha256};
    if (peers) return {recorded,...incidentPeers(row,peers === 'workload')};
    if (owners) return {recorded,...incidentOwners(row)};
    if (delta) return {recorded,...incidentComparison(row)};
    if (validity || incidents) return {recorded,...incidentDetail(row,validity)};
    if (row.status === 'restricted') {
      fields(row,'origin status');
      return {recorded,lines:['조회 권한이 제한되어 자산 참조를 표시할 수 없습니다.']};
    }
    fields(row,'buildSha256 collectionStatus deploymentSha256 origin references status traceSha256');
    requireFlow(row.status === 'complete' && ['partial','matched'].includes(row.collectionStatus) &&
      [row.traceSha256,row.buildSha256,row.deploymentSha256].every(digestValid) &&
      Array.isArray(row.references) && row.references.length <= 50);
    const lines = ['요청 지문 ' + row.traceSha256,'빌드 지문 ' + row.buildSha256,
      '배포 지문 ' + row.deploymentSha256];
    let last = '';
    for (const ref of row.references) {
      fields(ref,'assetSha256 kind sourceSha256');
      const {assetSha256,sourceSha256,kind} = ref;
      requireFlow(digestValid(assetSha256) && digestValid(sourceSha256) &&
        ['observed','declared'].includes(kind) && last < assetSha256 + sourceSha256 + kind);
      last = assetSha256 + sourceSha256 + kind;
      lines.push((kind === 'observed' ? '관측' : '선언') + ' 자산 지문 ' + assetSha256,
        '출처 지문 ' + sourceSha256);
    }
    if (!row.references.length) lines.push('연결된 자산 참조가 없습니다.');
    return {recorded,lines,partial:row.collectionStatus === 'partial'};
  }

  function incidentVerdict(ref, status) {
    const v = ref.validity;
    requireFlow(Number.isSafeInteger(ref.occurredAt) && ref.occurredAt >= 0);
    if (v.status === 'match') {
      fields(v,'status');
      return '발생 당시 배포와 자산의 연결을 확인했습니다.';
    }
    fields(v,'reason status');
    requireFlow(status === 'partial');
    if (v.reason === 'unverified_assets' && ['unknown','partial','conflict'].includes(v.status))
      return '자산 미확인 · 발생 당시 자산 목록과 연결의 유효 기간을 확인하세요.';
    requireFlow(v.status === 'unknown');
    if (v.reason === 'unverified_deployment') return '배포 미확인 · 발생 당시의 빌드와 배포 이력을 확인하세요.';
    requireFlow(v.reason === 'unverified_source');
    return '출처 미확인 · 선택한 출처가 당시에도 같은 연결을 보고했는지 확인하세요.';
  }

  function incidentPeers(row,hasWorkload=false) {
    if (!Object.hasOwn(row,'references')) return incidentDetail(row,true);
    requireFlow(Array.isArray(row.references) && row.references.length <= 50);
    const references = row.references.map(({sharing,...ref}) => ref);
    const view = incidentDetail({...row,references},true);
    view.incident.caption += ' · 공유 서비스 후보';
    if (!hasWorkload) view.incident.lines.push('조사 인지 시각과 장애 전파 여부는 미확인입니다.');
    row.references.forEach(({sharing,validity},i) => {
      const event = view.incident.events[i];
      const complete = sharing.status === 'complete';
      requireFlow(sharing.propagation === 'unknown' && (complete || row.status === 'partial'));
      if (validity.status !== 'match' || sharing.reason === 'candidate_limit') {
        fields(sharing,'propagation reason status');
        const limit = validity.status === 'match';
        requireFlow(limit ? sharing.status === 'partial' && sharing.reason === 'candidate_limit' :
          sharing.status === 'unknown' && sharing.reason === 'unverified_link');
        event.caption += ' · 공유 목록 미확인';
        event.lines.push(limit ? '후보가 50건을 넘었습니다. 조사 범위를 좁히세요.' : '먼저 사건 당시 자산 연결을 확인하세요.');
        return;
      }
      fields(sharing,complete ? 'candidates propagation status' : 'candidates propagation reason status');
      const candidates = sharing.candidates;
      requireFlow((complete || (sharing.status === 'partial' && sharing.reason === 'unknown_inventory')) &&
        Array.isArray(candidates) && candidates.length <= 50);
      event.caption += complete ? ' · 공유 후보 ' + candidates.length + '건' : ' · 전체 목록 미확인';
      if (!complete) event.lines.push('일부 후보가 빠졌을 수 있습니다. 당시 자산 목록의 수집 범위를 확인하세요.');
      validateCandidates(candidates);
      candidates.forEach(({serviceSha256,deploymentSha256,sourceSha256,kind},index) => {
        event.lines.push('후보 ' + (index+1) + (kind === 'observed' ? ' · 관측' : ' · 선언'),
          '서비스 지문 ' + serviceSha256,'배포 지문 ' + deploymentSha256,'출처 지문 ' + sourceSha256);
      });
    });
    return view;
  }

  function peerWorkload({actual,peers,parallel}) {
    const group = parallel.pm_core_incident_peer_workload;
    fields(group,'access actual synthetic');
    requireFlow(canonical(group.actual) === canonical(peers.actual) &&
      canonical(group.access) === canonical(peers.access));
    const row = group.synthetic;
    requireFlow(row.origin === 'synthetic');
    const view = assetDrilldown({actual,parallel:{pm_core_incident_shared_impact:peers}},
      false,false,false,false,'workload');
    if (row.status === 'restricted' || row.reason === 'gap')
      return {recorded:view.recorded,...incidentDetail(row,true)};
    if (!view.incident) return view;
    if (row.reason === 'unverified_peer' || row.reason === 'invalid_build') {
      fields(row,'origin reason status');
      requireFlow(['unknown','partial'].includes(row.status));
      return {recorded:view.recorded,lines:['공유 후보와 빌드 근거를 다시 확인하세요.']};
    }
    fields(row,'candidate collectionStatus evidence incident knownAt origin propagation reason selection sharingStatus status');
    const source = peers.synthetic;
    const index = source.references.findIndex(({sharing,validity,...ref}) =>
      validity.status === 'match' && canonical(ref) === canonical(row.incident));
    const candidate = source.references[index]?.sharing.candidates?.findIndex(
      item => canonical(item) === canonical(row.candidate));
    requireFlow(candidate >= 0 && canonical(source.selection) === canonical(row.selection) &&
      row.collectionStatus === source.collectionStatus && row.sharingStatus === source.status &&
      row.propagation === 'unknown' && Number.isSafeInteger(row.knownAt) &&
      row.knownAt >= row.incident.occurredAt && Array.isArray(row.evidence) && row.evidence.length <= 50);
    const lines = ['조사 인지 시각 ' + row.knownAt + '초(Unix 시간) · 장애 전파 여부는 미확인입니다.'];
    const builds = new Set();
    let observed = false;
    for (const link of row.evidence) {
      fields(link,'buildSha256 collectedAt kind sourceSha256 workloadSha256');
      requireFlow([link.buildSha256,link.workloadSha256,link.sourceSha256].every(digestValid) &&
        ['observed','declared'].includes(link.kind) && Number.isSafeInteger(link.collectedAt) &&
        link.collectedAt >= 0 && link.collectedAt <= row.knownAt);
      builds.add(link.buildSha256);
      observed ||= link.kind === 'observed';
      lines.push((link.kind === 'observed' ? '관측' : '선언') + ' · 수집 시각 ' + link.collectedAt + '초',
        '빌드 지문 ' + link.buildSha256,'워크로드 지문 ' + link.workloadSha256,'출처 지문 ' + link.sourceSha256);
    }
    let outcome;
    if (row.status === 'partial') {
      requireFlow(row.reason === 'incomplete_link' || (row.reason === 'query_limit' && row.evidence.length === 50));
      outcome = '부분 수집 · 연결 범위를 다시 확인하세요.';
      view.partial = true;
    } else {
      const [status,reason,message] = builds.size > 1 ?
        ['conflict','multiple_builds','빌드 충돌 · 배포 이력과 각 출처를 대조하세요.'] :
        observed ? ['match',null,'실행 관측'] : builds.size ?
        ['unknown','declaration_only','선언만 확인 · 실행 기록을 조회하세요.'] :
        ['unknown','no_link','실행 근거 없음 · 관측 기간과 수집 범위를 확인하세요.'];
      requireFlow(row.status === status && row.reason === reason);
      outcome = message;
    }
    view.incident.events[index].workload = {caption:'후보 ' + (candidate+1) + ' · ' + outcome,lines};
    return view;
  }

  function peerEvents({actual,peers,workload,parallel}) {
    const group = parallel.pm_core_peer_events;
    fields(group,'access actual synthetic');
    requireFlow(canonical(group.actual) === canonical(workload.actual) &&
      canonical(group.access) === canonical(workload.access));
    const view = peerWorkload({actual,peers,parallel:{pm_core_incident_peer_workload:workload}});
    const row = group.synthetic;
    requireFlow(row.origin === 'synthetic');
    if (row.status === 'restricted' || row.reason === 'gap')
      return {recorded:view.recorded,...incidentDetail(row,true)};
    if (!view.incident) return view;
    fields(row,'count match origin propagation references status workload');
    const run = workload.synthetic;
    const partial = row.status === 'partial';
    requireFlow(run.status === 'match' && run.candidate.kind === 'observed' &&
      canonical(row.workload) === canonical(run) && row.match === 'temporal_only' &&
      row.propagation === 'unknown' && (partial || row.status === 'complete') &&
      Array.isArray(row.references) && row.count === row.references.length && row.count <= 50);
    const seen = new Set([run.incident.sourceSha256 + run.incident.referenceSha256]);
    const lines = ['조사 인지 시각 ' + run.knownAt + '초(Unix 시간) · 동시 발생만으로 장애 전파를 판단할 수 없습니다.'];
    for (const ref of row.references) {
      fields(ref,'occurredAt referenceSha256 sourceSha256');
      const key = ref.sourceSha256 + ref.referenceSha256;
      requireFlow(ref.occurredAt === run.incident.occurredAt && digestValid(ref.sourceSha256) &&
        digestValid(ref.referenceSha256) && !seen.has(key));
      lines.push('상대 사건 ' + seen.size + ' · 발생 시각 ' + ref.occurredAt + '초',
        '출처 지문 ' + ref.sourceSha256,'참조 지문 ' + ref.referenceSha256);
      seen.add(key);
    }
    if (partial) {
      view.partial = true;
      lines.push('전체 건수는 미확인입니다. 상대 서비스의 수집 범위를 확인하세요.');
    }
    const caption = '같은 시각의 상대 사건 · ' + (partial ? '부분 수집' : row.count + '건 확인');
    view.incident.events.find(event => event.workload).workload.comparison = {caption,lines};
    return view;
  }

  function appendClaims(lines,claims) {
    let last = '';
    for (const claim of claims) {
      fields(claim,'kind ownerSha256 sourceSha256');
      const {kind,ownerSha256,sourceSha256} = claim;
      const key = ownerSha256 + sourceSha256 + kind;
      requireFlow(digestValid(ownerSha256) && digestValid(sourceSha256) &&
        ['observed','declared'].includes(kind) && key > last);
      last = key;
      lines.push((kind === 'observed' ? '관측' : '선언') + ' · 담당 지문 ' + ownerSha256,
        '담당 출처 지문 ' + sourceSha256);
    }
  }

  function peerOwners({actual,peers,workload,events,parallel}) {
    const group = parallel.pm_core_peer_owners;
    fields(group,'access actual synthetic');
    requireFlow(canonical(group.actual) === canonical(events.actual) &&
      canonical(group.access) === canonical(events.access));
    const view = peerEvents({actual,peers,workload,parallel:{pm_core_peer_events:events}});
    const row = group.synthetic;
    requireFlow(row.origin === 'synthetic');
    if (row.status === 'restricted' || row.reason === 'gap')
      return {recorded:view.recorded,...incidentDetail(row,true)};
    if (!view.incident) return view;
    const page = events.synthetic;
    const comparison = view.incident.events.find(event => event.workload)?.workload.comparison;
    if (!comparison) return view;
    if (!row.incident) {
      fields(row,row.reason === undefined ? 'origin status' : 'origin reason status');
      const conflict = row.status === 'conflict';
      requireFlow(conflict || row.status === 'partial' || row.status === 'unknown');
      comparison.lines.push(conflict ? '자산 기록 상충 · 담당자 판정을 보류하고 각 출처를 확인하세요.' :
        row.status === 'partial' ? '담당 근거 부분 수집 · 인계를 보류하세요.' :
        '자산 담당 미확인 · 상대 사건과 당시 자산 기록을 확인하세요.');
      return view;
    }
    const run = workload.synthetic;
    const index = page.references.findIndex(ref => canonical(ref) === canonical(row.incident));
    requireFlow(page.status === 'complete' && index >= 0 && row.knownAt === run.knownAt &&
      canonical(row.candidate) === canonical(run.candidate) && row.propagation === 'unknown' &&
      row.assetSha256 === run.selection.assetSha256 &&
      run.evidence.some(link => link.kind === 'observed' && link.buildSha256 === row.buildSha256));
    const base = 'assetSha256 buildSha256 candidate incident knownAt origin propagation status';
    const lines = ['공유 자산의 담당 기록입니다. 서비스 담당자는 미확인입니다.'];
    let outcome;
    if (row.status === 'reported' || row.status === 'conflict') {
      fields(row,base.replace(' incident',' claims incident'));
      requireFlow(Array.isArray(row.claims) && row.claims.length <= 50);
      const conflict = row.status === 'conflict';
      requireFlow(conflict || new Set(row.claims.map(c => c.ownerSha256)).size <= 1);
      outcome = conflict ? '담당 기록 상충 · 인계 보류' : '담당 기록 ' + row.claims.length + '건';
      appendClaims(lines,row.claims);
    } else {
      fields(row,base.replace(' status',' reason status'));
      requireFlow((row.status === 'unknown' && row.reason === 'missing_claim') ||
        (row.status === 'partial' && row.reason === 'claim_limit'));
      outcome = row.status === 'partial' ? '부분 수집 · 인계 보류' : '담당 미확인';
    }
    comparison.owners = {caption:'상대 사건 ' + (index+1) + ' · 공유 자산 · ' + outcome,lines};
    return view;
  }

  function peerRequests({actual,peers,workload,events,owners,parallel}) {
    const group = parallel.pm_core_peer_requests;
    fields(group,'access actual empty gap synthetic');
    requireFlow(canonical(group.actual) === canonical(events.actual) &&
      canonical(group.access) === canonical(events.access));
    const view = peerOwners({actual,peers,workload,events,parallel:{pm_core_peer_owners:owners}});
    const row = group.synthetic;
    requireFlow(row.origin === 'synthetic');
    if (row.status === 'restricted')
      return {recorded:view.recorded,lines:['조회 권한이 제한되어 요청을 확인할 수 없습니다.']};
    const comparison = view.incident?.events.find(event => event.workload)?.workload.comparison;
    if (!comparison) return view;
    if (row.status === 'partial') {
      fields(row,'origin reason status');
      requireFlow(['gap','request_limit'].includes(row.reason));
      comparison.lines.push(row.reason === 'gap' ? '수집 공백으로 요청 수를 확인할 수 없습니다.' :
        '요청 표시 한도 50건을 넘었습니다. 조사 범위를 좁혀 주세요.');
      return view;
    }
    fields(row,'buildSha256 candidate count incident knownAt match origin propagation references status');
    const run = workload.synthetic;
    const page = events.synthetic;
    const index = page.references.findIndex(ref => canonical(ref) === canonical(row.incident));
    const observed = run.evidence.filter(link => link.kind === 'observed');
    requireFlow(page.status === 'complete' && index >= 0 && row.status === 'complete' &&
      row.match === 'temporal_only' && row.propagation === 'unknown' && row.knownAt === run.knownAt &&
      canonical(row.candidate) === canonical(run.candidate) && observed.length > 0 &&
      observed.every(link => link.buildSha256 === row.buildSha256) &&
      Array.isArray(row.references) && row.count === row.references.length && row.count <= 50);
    comparison.lines.push('상대 사건 ' + (index+1) + ' · 같은 시각의 요청 ' + row.count +
      '건 확인 · 인과관계는 미확인입니다.');
    comparison.requests = row.references.map((ref,i) => {
      fields(ref,'collectedAt occurredAt referenceSha256 sourceSha256 workloadSha256');
      requireFlow(digestValid(ref.referenceSha256) && digestValid(ref.sourceSha256) &&
        observed.some(link => link.workloadSha256 === ref.workloadSha256) &&
        ref.occurredAt === row.incident.occurredAt && Number.isSafeInteger(ref.collectedAt) &&
        ref.occurredAt <= ref.collectedAt && ref.collectedAt <= row.knownAt);
      return {caption:'상대 사건 ' + (index+1) + ' · 요청 ' + (i+1) + ' · 발생 ' + ref.occurredAt +
        '초 · 수집 ' + ref.collectedAt + '초',lines:['요청 지문 ' + ref.referenceSha256,
        '요청 출처 지문 ' + ref.sourceSha256,'워크로드 지문 ' + ref.workloadSha256]};
    });
    return view;
  }

  function validateCandidates(candidates) {
    let last = '';
    candidates.forEach(item => {
      fields(item,'deploymentSha256 kind serviceSha256 sourceSha256');
      const {serviceSha256, deploymentSha256, sourceSha256, kind} = item;
      const key = serviceSha256 + deploymentSha256 + sourceSha256 + kind;
      requireFlow([serviceSha256,deploymentSha256,sourceSha256].every(digestValid) &&
        ['observed','declared'].includes(kind) && key > last);
      last = key;
    });
  }

  function matrixGroups(page, matrix) {
    const {candidates,count,...pins} = page;
    fields(matrix,'asset buildSha256 candidate count incident knownAt origin propagation request rows status usage');
    const {rows,count:size,...selection} = matrix;
    requireFlow(canonical(pins) === canonical(selection) && Array.isArray(rows) &&
      size === rows.length && size <= count);
    const sources = new Set(candidates.map(c => canonical(c)));
    const seen = new Set(), deployments = new Set();
    let previous = '', total = 0;
    const groups = rows.map((row, index) => {
      fields(row,'deploymentSha256 intervals observed serviceSha256');
      const {serviceSha256,deploymentSha256,observed,intervals} = row;
      const key = serviceSha256 + deploymentSha256;
      const order = (observed ? '0' : '1') + key;
      requireFlow(!deployments.has(key) && order > previous && Array.isArray(intervals) &&
        intervals.length && total + intervals.length <= 50 &&
        observed === intervals.some(i => i.kind === 'observed'));
      previous = order;
      total += intervals.length;
      deployments.add(key);
      const lines = ['서비스 지문 '+serviceSha256,'배포 지문 '+deploymentSha256];
      const unique = new Set();
      for (const interval of intervals) {
        fields(interval,'kind sourceSha256 validFrom validUntil');
        const {sourceSha256,kind,validFrom,validUntil} = interval;
        const source = canonical({serviceSha256,deploymentSha256,sourceSha256,kind});
        requireFlow(sources.has(source) && !unique.has(canonical(interval)) &&
          [validFrom,validUntil].every(Number.isSafeInteger) &&
          validFrom <= page.request.occurredAt && page.request.occurredAt < validUntil);
        seen.add(source);
        unique.add(canonical(interval));
        lines.push((kind === 'observed' ? '관측' : '선언')+' · 출처 지문 '+sourceSha256,
          '겹치는 구간 '+validFrom+' 이상 '+validUntil+' 미만');
      }
      return {caption:'배포 '+(index+1)+(observed ? ' · 관측 근거 있음' : ' · 선언만 있음'),lines};
    });
    requireFlow(seen.size === sources.size);
    return groups;
  }

  function deploymentTeams(matrix, groups, result) {
    requireFlow(result.origin === 'synthetic');
    if (result.status === 'unknown' || result.status === 'partial') {
      fields(result,'origin reason status');
      if (result.status === 'unknown') {
        requireFlow(result.reason === 'missing_team_at_cutoff');
        return '요청 시점의 배포 담당 근거가 없습니다. 담당 팀은 미확인입니다.';
      }
      requireFlow(['gap','claim_limit'].includes(result.reason));
      return result.reason === 'gap' ? '수집 공백으로 배포 담당을 확인할 수 없습니다.' :
        '담당 근거가 50건을 넘어 배포 담당을 확인할 수 없습니다.';
    }
    const {rows,count,status,...pins} = matrix;
    const {row,deploymentTeams:claims,status:outcome,...selection} = result;
    const index = rows.findIndex(item => canonical(item) === canonical(row));
    requireFlow(index >= 0 && canonical(pins) === canonical(selection) &&
      Array.isArray(claims) && claims.length > 0 && claims.length <= 50);
    const teams = new Set(), sources = new Set(), seen = new Set(), lines = [];
    for (const claim of claims) {
      fields(claim,'collectedAt sourceSha256 teamSha256 validFrom validUntil');
      const {teamSha256,sourceSha256,validFrom,validUntil,collectedAt} = claim;
      requireFlow(digestValid(teamSha256) && digestValid(sourceSha256) &&
        [validFrom,validUntil,collectedAt].every(Number.isSafeInteger) &&
        validFrom <= pins.request.occurredAt && pins.request.occurredAt < validUntil &&
        collectedAt <= pins.knownAt && !seen.has(canonical(claim)));
      seen.add(canonical(claim));
      teams.add(teamSha256);
      sources.add(sourceSha256);
      lines.push('담당 팀 지문 '+teamSha256,'담당 출처 지문 '+sourceSha256,
        '유효 구간 '+validFrom+' 이상 '+validUntil+' 미만 · 수집 시각 '+collectedAt);
    }
    requireFlow(outcome === (teams.size === 1 ? 'reported' : 'conflict'));
    const label = teams.size > 1 ? '담당 충돌' : sources.size > 1 ? '담당 일치' : '담당 보고';
    const group = groups[index];
    group.caption += ' · '+label;
    group.lines.push('요청 시각 '+pins.request.occurredAt+'의 배포 담당입니다. 자산 소유자와 구분합니다.');
    if (teams.size > 1) group.lines.push('팀이 다릅니다. 각 출처의 유효 구간과 수집 시각을 대조하세요.');
    group.lines.push(...lines);
  }

  function executionBuilds(matrix, groups, team, result) {
    const {deploymentTeams,status:teamStatus,buildSha256,...pins} = team;
    const index = matrix.rows.findIndex(row => canonical(row) === canonical(team.row));
    requireFlow(index >= 0 && result.origin === 'synthetic');
    const group = groups[index];
    group.lines.push('요청 빌드 지문 '+buildSha256);
    if (result.status === 'partial' || result.reason === 'no_link') {
      fields(result,'origin reason status');
      if (result.status === 'partial') {
        requireFlow(['gap','incomplete_link','query_limit'].includes(result.reason));
        group.lines.push('실행 근거가 일부만 수집되거나 조회됐습니다. 관측 빌드는 미확인입니다.');
      } else {
        requireFlow(result.status === 'unknown');
        group.lines.push('요청 시점에 연결된 실행 근거가 없습니다.');
      }
      return;
    }
    const {evidence,observedBuilds,status,reason,requestBuildSha256,...selection} = result;
    requireFlow(canonical(selection) === canonical(pins) && requestBuildSha256 === buildSha256 &&
      Array.isArray(evidence) && evidence.length > 0 && evidence.length <= 50);
    const observed = new Set();
    group.builds = evidence.map((item,i) => {
      fields(item,'buildSha256 collectedAt kind sourceSha256 validFrom validUntil workloadSha256');
      const {kind,validFrom,validUntil,collectedAt} = item;
      requireFlow(['declared','observed'].includes(kind) &&
        [item.buildSha256,item.workloadSha256,item.sourceSha256].every(v => digestValid(v)) &&
        [validFrom,validUntil,collectedAt].every(Number.isSafeInteger) &&
        validFrom <= pins.request.occurredAt && pins.request.occurredAt < validUntil &&
        collectedAt <= pins.knownAt);
      if (kind === 'observed') observed.add(item.buildSha256);
      const label = kind === 'observed' ? '관측' : '선언';
      return {caption:label+' 빌드 근거 '+(i+1)+(item.buildSha256 === buildSha256 ?
        ' · 요청 빌드와 일치' : ' · 요청 빌드와 다름'),
        lines:[label+' 빌드 지문 '+item.buildSha256,'워크로드 지문 '+item.workloadSha256,
          '실행 근거 출처 지문 '+item.sourceSha256,
          '유효 구간 '+validFrom+' 이상 '+validUntil+' 미만 · 수집 시각 '+collectedAt]};
    });
    requireFlow(canonical(observedBuilds) === canonical([...observed].sort()) &&
      status === (observed.size > 1 ? 'multiple' : observed.size ? 'match' : 'unknown') &&
      reason === (observed.size ? null : 'declaration_only'));
    group.caption += observed.size ? ' · 관측 빌드 '+observed.size+'개' : ' · 빌드 선언만 있음';
    if (!observed.size) group.lines.push('선언만 있어 실행 빌드는 미확인입니다.');
  }

  function segmentRequests(history, segment, result) {
    if (result === undefined) return ['이 구간의 요청은 조회하지 않았습니다.'];
    requireFlow(result.origin === 'synthetic');
    if (result.status === 'partial') {
      fields(result,'origin reason status');
      requireFlow(['gap','request_limit'].includes(result.reason));
      return [result.reason === 'gap' ? '요청을 일부만 수집해 건수를 확인할 수 없습니다.' :
        '요청이 50건을 넘어 표시할 수 없습니다.'];
    }
    fields(result,'count knownAt origin propagation references row segment status usage workloadSha256');
    requireFlow(result.status === 'complete' && result.propagation === 'unknown' && result.usage === 'unknown' &&
      canonical(result.row) === canonical(history.row) && canonical(result.segment) === canonical(segment) &&
      result.workloadSha256 === history.observation.workloadSha256 && result.knownAt === history.knownAt &&
      segment.observedBuilds.length && Array.isArray(result.references) &&
      result.count === result.references.length && result.count <= 50);
    const lines = ['구간 요청 '+result.count+'건 · 장애 전파와 자산 사용 여부는 미확인입니다.'];
    for (const ref of result.references) {
      fields(ref,'buildSha256 collectedAt occurredAt referenceSha256 sourceSha256');
      const {occurredAt,collectedAt,buildSha256,referenceSha256,sourceSha256} = ref;
      requireFlow([occurredAt,collectedAt].every(Number.isSafeInteger) &&
        segment.start <= occurredAt && occurredAt < segment.end &&
        occurredAt <= collectedAt && collectedAt <= history.knownAt &&
        segment.observedBuilds.includes(buildSha256) && digestValid(referenceSha256) && digestValid(sourceSha256));
      lines.push('발생 시각 '+occurredAt+' · 수집 시각 '+collectedAt+' · 빌드 지문 '+buildSha256+
        ' · 요청 지문 '+referenceSha256+' · 출처 지문 '+sourceSha256);
    }
    return lines;
  }

  function requestTeams(page, result) {
    if (result === undefined) return ['배포 담당을 조회하지 않았습니다.'];
    const {references,count,status,row,...pins} = page;
    requireFlow(status === 'complete' && count > 0);
    const group = {caption:'요청별 배포 담당',lines:[]};
    const request = references.find(ref => canonical(ref) === canonical(result.request));
    if (!['unknown','partial'].includes(result.status)) requireFlow(request);
    const notice = deploymentTeams({...pins,request,rows:[row]},[group],result);
    if (notice) return [notice];
    return [group.caption+' · 요청 '+(references.indexOf(request)+1),...group.lines];
  }

  function segmentAssets(page, team, result, shared) {
    if (result === undefined) return ['요청별 자산을 조회하지 않았습니다.'];
    requireFlow(result.origin === 'synthetic');
    if (result.status === 'partial') {
      fields(result,'origin reason status');
      requireFlow(['gap','reference_limit'].includes(result.reason));
      return [result.reason === 'gap' ? '자산을 일부만 수집해 연결 여부를 알 수 없습니다.' :
        '자산 근거가 50건을 넘어 연결 여부를 표시할 수 없습니다.'];
    }
    const {references,count,status,...pins} = page;
    const {request,sharedAssetSha256,sharedLinked,references:links,count:size,status:state,...context} = result;
    const index = references.findIndex(ref => canonical(ref) === canonical(request));
    requireFlow(status === 'complete' && index >= 0 && canonical(context) === canonical(pins) &&
      (!team?.request || canonical(team.request) === canonical(request)) &&
      digestValid(shared) && sharedAssetSha256 === shared && Array.isArray(links) &&
      size === links.length && size <= 50 && new Set(links.map(x => canonical(x))).size === size &&
      sharedLinked === links.some(x => x.assetSha256 === shared));
    const owners = new Map();
    const lines = [];
    for (const link of links) {
      fields(link,'assetSha256 collectedAt kind ownership sourceSha256 validFrom validUntil');
      const {assetSha256,sourceSha256,kind,validFrom,validUntil,collectedAt,ownership} = link;
      requireFlow(digestValid(assetSha256) && digestValid(sourceSha256) &&
        ['observed','declared'].includes(kind) && ['complete','conflict','partial'].includes(ownership) &&
        [validFrom,validUntil,collectedAt].every(Number.isSafeInteger) &&
        validFrom <= request.occurredAt && request.occurredAt < validUntil && collectedAt <= page.knownAt &&
        (!owners.has(assetSha256) || owners.get(assetSha256) === ownership));
      owners.set(assetSha256,ownership);
      lines.push((kind === 'observed' ? '관측' : '선언')+' 자산 지문 '+assetSha256+
        (ownership === 'conflict' ? ' · 자산 소유권 충돌' : ownership === 'partial' ? ' · 소유권 미확인' : ''),
        '자산 출처 지문 '+sourceSha256+' · 유효 시각 '+validFrom+' 이상 '+validUntil+' 미만 · 수집 시각 '+collectedAt);
    }
    requireFlow(state === (!size ? 'empty' : links.some(x => x.ownership === 'conflict') ? 'conflict' : 'complete'));
    const summary = !size ? '연결된 자산 0건' : sharedLinked ? '처음 조사한 공유 자산과 연결됨' : '다른 자산에만 연결됨';
    return ['요청 '+(index+1)+' · '+summary+' · 실제 사용과 장애 전파는 미확인입니다.',...lines];
  }

  function assetContacts(assets, team, result) {
    requireFlow(result.origin === 'synthetic');
    if (result.status === 'partial') {
      fields(result,'origin reason status');
      requireFlow(['gap','claim_limit'].includes(result.reason));
      return {title:'자산 소유 신고 · 일부만 확인',lines:[result.reason === 'gap' ?
        '수집 공백으로 소유 신고를 비교할 수 없습니다.' : '신고 근거가 50건을 넘어 비교를 보류합니다.']};
    }
    const {actualOwnership,confirmWith,deploymentStatus,ownerClaims,reason,selectedAsset,status,...pins} = result;
    const index = assets.references.findIndex(ref => canonical(ref) === canonical(selectedAsset));
    requireFlow(index >= 0 && actualOwnership === 'unknown' &&
      canonical({...pins,status:deploymentStatus}) === canonical(team) &&
      canonical(assets.request) === canonical(team.request) &&
      Array.isArray(ownerClaims) && ownerClaims.length <= 50);
    const owners = new Set(), seen = new Set(), lines = [];
    for (const claim of ownerClaims) {
      fields(claim,'collectedAt kind ownerSha256 sourceSha256 validFrom validUntil');
      const {ownerSha256,sourceSha256,validFrom,validUntil,collectedAt,kind} = claim;
      requireFlow(digestValid(ownerSha256) && digestValid(sourceSha256) &&
        ['declared','observed'].includes(kind) && !seen.has(canonical(claim)) &&
        [validFrom,validUntil,collectedAt].every(Number.isSafeInteger) &&
        validFrom <= team.request.occurredAt && team.request.occurredAt < validUntil &&
        collectedAt <= team.knownAt);
      owners.add(ownerSha256);
      seen.add(canonical(claim));
      lines.push('신고 팀 지문 '+ownerSha256,(kind === 'observed' ? '관측' : '선언')+
        ' · 신고 출처 지문 '+sourceSha256,'유효 구간 '+validFrom+' 이상 '+validUntil+' 미만 · 수집 시각 '+collectedAt);
    }
    const teams = [...new Set(team.deploymentTeams.map(x => x.teamSha256))].sort();
    const match = teams.length === 1 && owners.size === 1 && owners.has(teams[0]);
    requireFlow(status === (!owners.size ? 'unknown' : owners.size > 1 ? 'conflict' : 'reported') &&
      reason === (owners.size ? null : 'missing_owner_at_cutoff') &&
      canonical(confirmWith) === canonical(match ? [] : teams));
    const label = !owners.size ? '해당 시점의 소유 신고 없음' : owners.size > 1 ? '소유 신고 상충' :
      match ? '신고 팀과 배포 담당 일치' : '배포 담당에게 별도 확인 필요';
    return {title:'자산 '+(index+1)+' · '+label,lines:['실제 소유권은 미확인입니다.',
      '선택한 자산 지문 '+selectedAsset.assetSha256,...confirmWith.map(id => '확인할 배포 팀 지문 '+id),...lines]};
  }

  function assetEvents(contact, page) {
    requireFlow(page.origin === 'synthetic' && contact.selectedAsset);
    if (page.status === 'partial') {
      fields(page,'origin reason status');
      const reasons = new Map([['gap','수집 공백이 있습니다.'],['event_limit','사건이 50건을 넘었습니다.'],
        ['conflicting_event','같은 사건의 시각 정보가 서로 다릅니다.']]);
      requireFlow(reasons.has(page.reason));
      return {title:'자산 사건 · 일부만 확인',lines:[reasons.get(page.reason)+' 사건 수는 미확인입니다.']};
    }
    const {references,count,status,causation,...pins} = page;
    const keys = ['origin','knownAt','request','row','workloadSha256','segment','selectedAsset','usage','propagation'];
    requireFlow(canonical(pins) === canonical(Object.fromEntries(keys.map(key => [key,contact[key]]))) &&
      causation === 'unknown' && Array.isArray(references) && count === references.length && count <= 50 &&
      status === (count ? 'complete' : 'empty'));
    const at = contact.request.occurredAt;
    const lines = ['요청 시각 '+at+' · 조사 시각 '+contact.knownAt+'까지 인지한 합성 사건입니다. 장애 원인은 미확인입니다.'];
    const seen = new Set();
    for (const item of references) {
      fields(item,'knownAt referenceSha256 sourceSha256 validFrom validUntil');
      const {knownAt,referenceSha256,sourceSha256,validFrom,validUntil} = item;
      const key = sourceSha256+referenceSha256;
      requireFlow(digestValid(referenceSha256) && digestValid(sourceSha256) && !seen.has(key) &&
        [knownAt,validFrom,validUntil].every(Number.isSafeInteger) &&
        validFrom <= at && at < validUntil && validFrom <= knownAt && knownAt <= contact.knownAt);
      seen.add(key);
      lines.push('유효 구간 '+validFrom+' 이상 '+validUntil+' 미만 · 인지 시각 '+knownAt,
        '사건 지문 '+referenceSha256,'사건 출처 지문 '+sourceSha256);
    }
    return {title:'자산 사건 · 조회 범위 내 '+count+'건',lines};
  }

  function componentViews(events, pages) {
    const views = pages.map((page,i) => {
      requireFlow(page.origin === 'synthetic');
      if (page.status === 'partial' || page.status === 'unknown') {
        fields(page,'origin reason status');
        const reasons = page.status === 'partial' ?
          new Map([['manifest_gap','부분 수집'],['manifest_limit','명세 50건 초과'],['component_limit','구성요소 50건 초과']]) :
          new Map([['missing_manifest','명세 누락'],['late_manifest','조사 이후 수집']]);
        requireFlow(reasons.has(page.reason));
        return {title:'빌드 구성요소 · '+reasons.get(page.reason),lines:['버전 비교는 미확인입니다.']};
      }
      const {references,count:eventCount,status:eventStatus,...pins} = events[i];
      const {selectedEvent,execution,status,count,components,manifests,...context} = page;
      requireFlow(eventStatus === 'complete' && canonical(pins) === canonical(context) &&
        references.some(ref => canonical(ref) === canonical(selectedEvent)) && execution === 'unknown' &&
        Array.isArray(manifests) && manifests.length && manifests.length <= 50 &&
        Array.isArray(components) && count === components.length && count <= 50 &&
        status === (count ? 'complete' : 'empty'));
      const lines = ['사건 지문 '+selectedEvent.referenceSha256,'사건 출처 지문 '+selectedEvent.sourceSha256,
        '명세에 포함된 항목입니다. 실제 실행과 장애 원인은 미확인입니다.'];
      const sources = new Set(), seen = new Set();
      for (const m of manifests) {
        fields(m,'knownAt sourceSha256');
        requireFlow(digestValid(m.sourceSha256) && Number.isSafeInteger(m.knownAt) &&
          m.knownAt >= 0 && m.knownAt <= page.knownAt && !sources.has(canonical(m)));
        sources.add(canonical(m));
        lines.push('명세 출처 지문 '+m.sourceSha256+' · 인지 시각 '+m.knownAt);
      }
      for (const item of components) {
        fields(item,'knownAt nameSha256 sourceSha256 versionSha256');
        const {nameSha256,versionSha256,...source} = item;
        requireFlow(digestValid(nameSha256) && digestValid(versionSha256) &&
          sources.has(canonical(source)) && !seen.has(canonical(item)));
        seen.add(canonical(item));
        lines.push('이름 지문 '+nameSha256,'버전 지문 '+versionSha256,
          '출처 지문 '+item.sourceSha256+' · 인지 시각 '+item.knownAt);
      }
      return {title:'빌드 구성요소 · 명세 내 '+count+'건',lines};
    });
    if (pages.every(p => p.status === 'complete')) {
      const versions = (page,name) => [...new Set(page.components.filter(c => c.nameSha256 === name)
        .map(c => c.versionSha256))].sort();
      for (const name of new Set(pages[1].components.map(c => c.nameSha256))) {
        const [before,after] = pages.map(p => versions(p,name));
        if (before.length) views[1].lines.push('같은 이름의 버전 목록이 교체 전과 '+
          (canonical(before) === canonical(after) ? '같습니다.' : '다릅니다.')+' 이름 지문 '+name);
      }
    }
    return views;
  }

  function deploymentLines(ref, cutoff, seen) {
    fields(ref,'assetKind assetKnownAt assetSha256 assetSourceSha256 buildIdentitySha256 deploymentSha256 linkKnownAt linkSourceSha256 manifestKnownAt manifestSourceSha256 serviceSha256 workloadSha256');
    requireFlow(Object.keys(ref).filter(k => k.endsWith('Sha256')).every(k => digestValid(ref[k])) &&
      [ref.linkKnownAt,ref.manifestKnownAt,ref.assetKnownAt].every(t => Number.isSafeInteger(t) && t >= 0 && t <= cutoff) &&
      ['declared','observed'].includes(ref.assetKind) && !seen.has(canonical(ref)));
    seen.add(canonical(ref));
    return ['서비스 지문 '+ref.serviceSha256,'배포 지문 '+ref.deploymentSha256,'빌드 지문 '+ref.buildIdentitySha256,
      '워크로드 지문 '+ref.workloadSha256,'자산 지문 '+ref.assetSha256+(ref.assetKind === 'observed' ? ' · 관측' : ' · 신고'),
      '명세 출처 지문 '+ref.manifestSourceSha256+' · 인지 시각 '+ref.manifestKnownAt,
      '워크로드 연결 출처 지문 '+ref.linkSourceSha256+' · 인지 시각 '+ref.linkKnownAt,
      '자산 출처 지문 '+ref.assetSourceSha256+' · 인지 시각 '+ref.assetKnownAt];
  }

  // The enclosing request comparison has already validated both windows and their counts.
  function failureCalls(page, result) {
    requireFlow(result.origin === 'synthetic' && page.origin === 'synthetic');
    if (result.reason) {
      fields(result,'origin reason status');
      const notice = new Map([
        ['partial/downstream_gap','하위 호출 수집 누락'],['partial/missing_mapping','배포와 자산 연결 누락'],
        ['partial/late_call','조사 시점 이후에 수집된 하위 호출입니다.'],
        ['partial/late_mapping','조사 시점 이후에 확인된 자산 연결입니다.'],
        ['partial/downstream_limit','하위 호출 표시 한도 초과'],
        ['conflict/ambiguous_mapping','배포와 자산 연결이 서로 상충합니다.']
      ]).get(result.status+'/'+result.reason);
      requireFlow(notice);
      return {notice};
    }
    fields(result,'causation count knownAt operationSha256 origin references selectedFailure side status');
    const {selectedFailure:failure,side,references,count,knownAt} = result;
    requireFlow(page.status === 'complete' && result.causation === 'unknown' &&
      result.operationSha256 === page.operationSha256 && knownAt === page.knownAt &&
      ['before','after'].includes(side) && failure.outcome === 'failure' &&
      page[side].references.some(row => canonical(row) === canonical(failure)) &&
      Array.isArray(references) && count === references.length && count <= 50 &&
      result.status === (count ? 'complete' : 'empty'));
    const seen = new Set();
    const labels = {callSha256:'호출',callSourceSha256:'호출 출처',serviceSha256:'서비스',
      buildIdentitySha256:'빌드',deploymentSha256:'배포',workloadSha256:'워크로드',
      linkSourceSha256:'배포 연결 출처',assetSha256:'자산',assetSourceSha256:'자산 출처'};
    const lines = ['합성 자료 · 장애 원인은 미확인입니다.','실패 요청 지문 '+failure.referenceSha256,
      '요청 출처 지문 '+failure.sourceSha256];
    for (const ref of references) {
      fields(ref,'assetKind assetKnownAt assetSha256 assetSourceSha256 buildIdentitySha256 callSha256 callSourceSha256 collectedAt deploymentSha256 linkKnownAt linkSourceSha256 occurredAt serviceSha256 workloadSha256');
      const key = ref.callSourceSha256+ref.callSha256;
      requireFlow(!seen.has(key) && ['declared','observed'].includes(ref.assetKind) &&
        ref.occurredAt === failure.occurredAt && ref.collectedAt >= ref.occurredAt &&
        [ref.collectedAt,ref.assetKnownAt,ref.linkKnownAt].every(t => Number.isSafeInteger(t) && t >= 0 && t <= knownAt));
      seen.add(key);
      lines.push('하위 호출 실패 '+seen.size+' · 발생 '+ref.occurredAt+' · 수집 '+ref.collectedAt,
        '배포 연결 확인 '+ref.linkKnownAt+' · 자산 확인 '+ref.assetKnownAt+' · '+(ref.assetKind === 'observed' ? '관측' : '신고'));
      for (const [field,label] of Object.entries(labels)) {
        requireFlow(digestValid(ref[field]));
        lines.push(label+' 지문 '+ref[field]);
      }
    }
    return {failure:page[side].references.find(row => canonical(row) === canonical(failure)),
      title:(side === 'before' ? '교체 전' : '교체 후')+' 실패 요청의 하위 호출 실패 · '+(count ? count+'건' : '확인된 0건'),lines};
  }

  // The parent call list has already been verified against the request windows.
  function sharedEventHandoff(page, owner) {
    requireFlow(owner.origin === 'synthetic');
    if (owner.status === 'partial' && owner.reason === 'asset_team_gap') {
      fields(owner,'origin reason status');
      return {notice:'자산 담당 이력이 수집되지 않았습니다.'};
    }
    const {references,count,status:state,...expected} = page;
    const {selectedEvent,atFailure,atInvestigation,status,changed,...pins} = owner;
    requireFlow(state === 'complete' && canonical(expected) === canonical(pins) &&
      references.some(event => canonical(event) === canonical(selectedEvent)));
    const lines = ['합성 자료 · 자산 담당 팀을 비교합니다. 서비스 담당 팀과 장애 원인은 미확인입니다.',
      '사건 지문 '+selectedEvent.referenceSha256+' · 출처 '+selectedEvent.sourceSha256];
    function snapshot(row,at,label) {
      requireFlow(row.at === at);
      if (row.status !== 'reported') {
        fields(row,'at reason status');
        const reason = new Map([['partial/missing_asset_team','이력 누락'],['partial/late_asset_team','수집 지연'],
          ['partial/asset_team_limit','표시 한도 초과'],['conflict/conflicting_asset_team','이력 상충']])
          .get(row.status+'/'+row.reason);
        requireFlow(reason);
        lines.push(label+' ('+at+') · '+reason);
        return;
      }
      fields(row,'at references status teamSha256');
      requireFlow(digestValid(row.teamSha256) && Array.isArray(row.references) &&
        row.references.length > 0 && row.references.length <= 50);
      lines.push(label+' ('+at+') · 자산 담당 팀 지문 '+row.teamSha256);
      for (const ref of row.references) {
        fields(ref,'collectedAt sourceSha256 validFrom validUntil');
        const {collectedAt,sourceSha256,validFrom,validUntil} = ref;
        requireFlow(digestValid(sourceSha256) && [collectedAt,validFrom,validUntil].every(Number.isSafeInteger) &&
          validFrom >= 0 && validFrom <= at && at < validUntil && collectedAt >= 0 && collectedAt <= page.knownAt);
        lines.push('출처 '+sourceSha256+' · 유효 기간 '+validFrom+' 이상 '+validUntil+' 미만 · 수집 시각 '+collectedAt);
      }
    }
    snapshot(atFailure,page.selectedPeerFailure.occurredAt,'사건 당시(실패 요청 시각)');
    snapshot(atInvestigation,page.knownAt,'조사 시점');
    const states = [atFailure.status,atInvestigation.status];
    requireFlow(status === (states.includes('conflict') ? 'conflict' : states.includes('partial') ? 'partial' : 'complete') &&
      changed === (status === 'complete' ? atFailure.teamSha256 !== atInvestigation.teamSha256 : null));
    return {title:'합성 사건 · 자산 담당 팀 비교 · '+(changed === null ? '변경 미확인' : changed ? '변경' : '동일'),lines};
  }

  function serviceDestinations(owner, history) {
    requireFlow(history.origin === 'synthetic');
    const reason = new Map([
      ['partial/service_history_gap','배포 이력 누락 또는 수집 공백'],
      ['partial/late_service_history','배포 이력 수집 지연'],
      ['partial/service_history_limit','배포 이력 표시 한도 초과'],
      ['partial/ambiguous_destination','현재 자산을 하나로 특정할 수 없음'],
      ['partial/unobserved_asset','실제 사용 근거 누락'],
      ['conflict/conflicting_service_history','배포 이력 상충']
    ]).get(history.status+'/'+history.reason);
    if (reason) return {notice:'합성 사건 · 현재 배포 미확인 · '+reason};
    fields(history,'atFailure atInvestigation change knownAt origin selectedEvent selectedPeerFailure serviceTeam status');
    const {atFailure:old,atInvestigation:rows,knownAt} = history;
    const {assetSha256,generationSha256,...peer} = old;
    requireFlow(history.status === 'complete' && history.serviceTeam === 'unknown' &&
      knownAt === owner.knownAt && canonical(history.selectedEvent) === canonical(owner.selectedEvent) &&
      canonical(history.selectedPeerFailure) === canonical(owner.selectedPeerFailure) &&
      canonical(peer) === canonical(owner.selectedPeer) && generationSha256 === owner.generationSha256 &&
      assetSha256 === owner.selectedCall.assetSha256 && digestValid(assetSha256) && old.assetKind === 'observed' && Array.isArray(rows) && rows.length && rows.length <= 50);
    const builds = new Map([[old.deploymentSha256,old.buildIdentitySha256]]);
    const assets = new Map(), deployments = new Set();
    const choices = rows.map((row,index) => {
      fields(row,'assetKind assetKnownAt assetSha256 assetSourceSha256 buildIdentitySha256 deploymentSha256 generationSha256 linkKnownAt linkSourceSha256 validFrom validUntil workloadSha256');
      const {deploymentSha256:id,buildIdentitySha256:build,assetSha256:asset,generationSha256:gen} = row;
      requireFlow(row.assetKind === 'observed' &&
        [id,build,asset,gen,row.workloadSha256,row.assetSourceSha256,row.linkSourceSha256].every(digestValid) &&
        [row.validFrom,row.validUntil,row.linkKnownAt,row.assetKnownAt].every(t => Number.isSafeInteger(t) && t >= 0) &&
        row.validFrom <= knownAt && knownAt < row.validUntil && Math.max(row.linkKnownAt,row.assetKnownAt) <= knownAt &&
        (!builds.has(id) || builds.get(id) === build) && (!assets.has(asset) || assets.get(asset) === gen));
      builds.set(id,build);
      deployments.add(id);
      assets.set(asset,gen);
      const change = asset !== assetSha256 ? 'moved' : gen !== generationSha256 ? 'replaced' : 'retained';
      const label = {moved:'자원 이동',replaced:'세대 교체',retained:'자원 유지'}[change];
      return {change,title:'배포 근거 '+(index+1)+' · '+label+' · '+id.slice(0,10),
        lines:['배포 '+id,'빌드 '+build,'자산 '+asset,'세대 '+gen,'워크로드 '+row.workloadSha256,
          '배포 연결 출처 '+row.linkSourceSha256,'자산 출처 '+row.assetSourceSha256,
          '유효 기간 '+row.validFrom+' 이상 '+row.validUntil+' 미만']};
    });
    requireFlow(deployments.size > 1 ? history.change === 'concurrent' :
      assets.size === 1 && history.change === choices[0].change);
    return {title:'합성 사건 · 현재 배포 '+deployments.size+'건'+(deployments.size > 1 ? ' · 동시 배포' : ''),
      lines:['조사 시각 '+knownAt+' · 서비스 담당 팀과 장애 원인은 미확인입니다.',
        '사건 '+history.selectedEvent.referenceSha256,'실패 요청 '+history.selectedPeerFailure.referenceSha256,
        '실패 당시 자산 '+assetSha256,'당시 세대 '+generationSha256],choices};
  }

  function componentDeltaView(delta, inventory) {
    requireFlow(inventory.origin === 'synthetic');
    const problem = new Map([
      ['partial/inventory_gap','수집 공백'],['partial/missing_inventory','명세 누락'],
      ['partial/late_inventory','명세 수집 지연'],['conflict/conflicting_inventory','명세 상충'],
      ['unknown/unverified_dependency_pair','선택한 호출 불일치']
    ]).get(inventory.status+'/'+inventory.reason);
    if (problem) {
      fields(inventory,'origin reason status');
      return {notice:'합성 자료 · 구성요소 미확인 · '+problem};
    }
    fields(inventory,'afterCall beforeCall causation components execution inventories knownAt origin selectedPeerFailure selectedRecurrence serviceSha256 status');
    const {components,inventories,knownAt,serviceSha256} = inventory;
    const index = delta.services.findIndex(row => row.serviceSha256 === serviceSha256 && row.observation === 'both');
    requireFlow(index >= 0 && knownAt === delta.knownAt && inventory.execution === 'unknown' &&
      inventory.causation === 'unknown' && Array.isArray(components) && components.length <= 100 &&
      inventory.status === (components.length ? 'complete' : 'empty') &&
      ['selectedPeerFailure','selectedRecurrence'].every(k => canonical(inventory[k]) === canonical(delta[k])));
    fields(inventories,'after before');
    const sources = [], totals = {before:0,after:0};
    for (const [side,label] of [['before','첫 실패'],['after','재실패']]) {
      const call = inventory[side+'Call'], refs = inventories[side];
      requireFlow(delta.services[index][side].some(c => canonical(c) === canonical(call)) &&
        Array.isArray(refs) && refs.length > 0 && refs.length <= 50);
      sources.push(label+' 빌드 '+call.buildIdentitySha256,label+' 호출 '+call.callSha256,
        label+' 호출 출처 '+call.callSourceSha256);
      const seen = new Set();
      for (const ref of refs) {
        fields(ref,'knownAt sourceSha256');
        requireFlow(digestValid(ref.sourceSha256) && Number.isSafeInteger(ref.knownAt) &&
          ref.knownAt >= 0 && ref.knownAt <= knownAt && !seen.has(canonical(ref)));
        seen.add(canonical(ref));
        sources.push(label+' 명세 출처 '+ref.sourceSha256+' · 확인 시각 '+ref.knownAt);
      }
    }
    const packages = new Set();
    const labels = {added:'추가',removed:'제거',version_changed:'버전 변경',unchanged:'유지'};
    const rows = components.map(row => {
      fields(row,'afterVersionsSha256 beforeVersionsSha256 change nameSha256 namespaceSha256');
      const {namespaceSha256:ns,nameSha256:name,beforeVersionsSha256:a,afterVersionsSha256:b} = row;
      requireFlow(digestValid(ns) && digestValid(name) && !packages.has(ns+name));
      packages.add(ns+name);
      for (const side of ['before','after']) {
        const versions = row[side+'VersionsSha256'];
        requireFlow(Array.isArray(versions) && versions.every((v,i) => digestValid(v) && (!i || versions[i-1] < v)));
        totals[side] += versions.length;
        requireFlow(totals[side] <= 50);
      }
      const change = !a.length ? 'added' : !b.length ? 'removed' : canonical(a) === canonical(b) ? 'unchanged' : 'version_changed';
      requireFlow((a.length || b.length) && change === row.change);
      return {title:labels[change]+' · '+ns.slice(0,8)+' / '+name.slice(0,8),
        lines:['이름 공간 '+ns,'구성요소 '+name,'첫 실패 버전 '+(a.join(' · ') || '없음'),
          '재실패 버전 '+(b.join(' · ') || '없음')]};
    });
    return {index,sources,rows};
  }

  function dependencyPaths(inventory, page) {
    requireFlow(page.origin === 'synthetic');
    const problem = new Map([
      ['partial/path_limit','경로 한도 초과'],['partial/declaration_gap','선언 수집 공백'],
      ['partial/missing_declarations','선언 누락'],['partial/late_declarations','선언 수집 지연'],
      ['partial/unresolved_path','도달 경로 미확인'],['conflict/conflicting_declarations','선언 상충'],
      ['unknown/unverified_component','선택한 구성요소 불일치']
    ]).get(page.status+'/'+page.reason);
    if (problem) {
      fields(page,'origin reason status');
      return {notice:'합성 자료 · '+problem+' · 실행 여부와 장애 원인은 미확인입니다.'};
    }
    fields(page,'after before causation execution knownAt origin selectedComponent selectedPeerFailure selectedRecurrence serviceSha256 status');
    const selected = page.selectedComponent;
    const index = inventory.components.findIndex(row => canonical(row) === canonical(selected));
    requireFlow(index >= 0 && selected.change === 'version_changed' && page.status === 'complete' &&
      ['knownAt','serviceSha256','selectedPeerFailure','selectedRecurrence','execution','causation']
        .every(k => canonical(page[k]) === canonical(inventory[k])));
    const sides = ['before','after'].map((side,i) => {
      const group = page[side];
      fields(group,'call cycleDetected declarations inventories paths');
      const {call,cycleDetected,declarations,paths} = group;
      requireFlow(canonical(call) === canonical(inventory[side+'Call']) &&
        canonical(group.inventories) === canonical(inventory.inventories[side]) &&
        typeof cycleDetected === 'boolean' && Array.isArray(paths) && paths.length <= 50 &&
        Array.isArray(declarations) && declarations.length > 0 && declarations.length <= 50);
      const lines = ['빌드 '+call.buildIdentitySha256];
      if (cycleDetected) lines.push('순환이 있어 같은 구성요소로 되돌아가는 경로는 제외했습니다.');
      const refs = new Set();
      for (const ref of declarations) {
        fields(ref,'knownAt sourceSha256');
        requireFlow(digestValid(ref.sourceSha256) && Number.isSafeInteger(ref.knownAt) &&
          ref.knownAt >= 0 && ref.knownAt <= page.knownAt && !refs.has(canonical(ref)));
        refs.add(canonical(ref));
        lines.push('선언 출처 '+ref.sourceSha256+' · 확인 시각 '+ref.knownAt);
      }
      const versions = new Set(), seen = new Set();
      const routes = paths.map(({kind,nodes},j) => {
        fields(paths[j],'kind nodes');
        requireFlow(Array.isArray(nodes) && nodes.length > 0 && nodes.length <= 256 &&
          kind === (nodes.length === 1 ? 'direct' : 'transitive') && !seen.has(canonical(nodes)));
        seen.add(canonical(nodes));
        const unique = new Set();
        const steps = nodes.map((part,n) => {
          fields(part,'nameSha256 namespaceSha256 versionSha256');
          requireFlow(Object.values(part).every(v => digestValid(v)) && !unique.has(canonical(part)));
          unique.add(canonical(part));
          return (n+1)+'. 이름 공간 '+part.namespaceSha256+' · 구성요소 '+part.nameSha256+' · 버전 '+part.versionSha256;
        });
        const target = nodes[nodes.length-1];
        requireFlow(target.namespaceSha256 === selected.namespaceSha256 && target.nameSha256 === selected.nameSha256);
        versions.add(target.versionSha256);
        return {title:(kind === 'direct' ? '직접 의존' : '전이 의존')+' · '+nodes.length+'단계',steps};
      });
      requireFlow(canonical([...versions].sort()) === canonical(selected[side+'VersionsSha256']));
      return {title:(i ? '재실패' : '첫 실패')+' 빌드 · '+paths.length+'개 경로',lines,routes};
    });
    return {index,sides};
  }

  function dependencyRoots(page, result, sides) {
    // Rebuild the version pairs from the already validated routes before linking details.
    const groups = new Map(), expected = {...page};
    for (const side of ['before','after']) {
      const {paths,...metadata} = page[side];
      expected[side] = metadata;
      paths.forEach(({kind,nodes},index) => {
        const {namespaceSha256,nameSha256,versionSha256} = nodes[0];
        const id = namespaceSha256+nameSha256;
        if (!groups.has(id)) groups.set(id,{namespaceSha256,nameSha256,before:new Map(),after:new Map()});
        const pairs = groups.get(id)[side];
        const reached = nodes[nodes.length-1].versionSha256;
        const key = versionSha256+reached+kind;
        if (!pairs.has(key)) pairs.set(key,{rootVersionSha256:versionSha256,reachedVersionSha256:reached,kind,routes:[]});
        pairs.get(key).routes.push(sides[side === 'before' ? 0 : 1].routes[index]);
      });
    }
    const ordered = map => [...map.keys()].sort().map(key => map.get(key));
    const roots = ordered(groups);
    expected.roots = roots.map(({namespaceSha256,nameSha256,before,after}) => {
      const counts = map => ordered(map).map(({routes,...pair}) => ({...pair,pathCount:routes.length}));
      const row = {namespaceSha256,nameSha256,before:counts(before),after:counts(after),
        observation:!before.size ? 'after_only' : !after.size ? 'before_only' : 'both'};
      if (row.observation === 'both') row.changed = canonical(row.before) !== canonical(row.after);
      return row;
    });
    requireFlow(canonical(expected) === canonical(result));
    return roots.map((root,i) => {
      const row = expected.roots[i];
      const label = {before_only:'첫 실패에서만 관측',after_only:'재실패에서만 관측',
        both:row.changed ? '버전 쌍 또는 경로 수 변경' : '버전 쌍과 경로 수 동일'}[row.observation];
      return {title:'직접 의존 항목 '+(i+1)+' · '+root.namespaceSha256.slice(0,8)+' / '+root.nameSha256.slice(0,8)+' · '+label,
        lines:['이름 공간 '+root.namespaceSha256,'구성요소 '+root.nameSha256],
        builds:['before','after'].map((side,j) => ({
          title:(j ? '재실패' : '첫 실패')+' 빌드',lines:sides[j].lines,pairs:ordered(root[side])
        }))};
    });
  }

  function dependencyEdges(page, result, comparison, sides) {
    const {roots,...metadata} = result;
    const selectedRoot = roots.find(root => canonical(root) === canonical(comparison.selectedRoot));
    requireFlow(selectedRoot);
    const key = n => n.namespaceSha256+n.nameSha256+n.versionSha256;
    const groups = new Map();
    for (const [j,side] of ['before','after'].entries()) {
      page[side].paths.forEach(({nodes},index) => {
        if (nodes[0].namespaceSha256 !== selectedRoot.namespaceSha256 ||
            nodes[0].nameSha256 !== selectedRoot.nameSha256) return;
        for (let i=1; i<nodes.length; i++) {
          const parent = nodes[i-1], child = nodes[i], id = key(parent)+key(child);
          if (!groups.has(id)) groups.set(id,{parent,child,before:[],after:[]});
          groups.get(id)[side].push(sides[j].routes[index]);
        }
      });
    }
    const rows = [...groups.keys()].sort().map(id => groups.get(id));
    const edges = rows.map(({parent,child,before,after}) => ({
      parent,child,before:before.length,after:after.length,
      observation:!before.length ? 'after_only' : !after.length ? 'before_only' : 'both'
    }));
    requireFlow(canonical(comparison) === canonical({...metadata,selectedRoot,edges}));
    return {root:roots.indexOf(selectedRoot)+1,rows,sides};
  }

  function attachBypasses(view,page,{edges,...metadata},impact) {
    const index = edges.findIndex(edge => canonical(edge) === canonical(impact.selectedEdge));
    requireFlow(index >= 0);
    const selectedEdge = edges[index];
    const expected = {...metadata,selectedEdge,runtimeImpact:'unknown'};
    // A directed edge can also occur in paths from other direct dependencies.
    const builds = ['before','after'].map((side,j) => {
      const versions = new Map();
      page[side].paths.forEach(({nodes,kind},i) => {
        const version = nodes[nodes.length-1].versionSha256;
        if (!versions.has(version)) versions.set(version,{groups:new Map(),routes:[]});
        const {groups,routes} = versions.get(version);
        const root = nodes[0];
        const key = root.namespaceSha256+root.nameSha256+root.versionSha256+kind;
        if (!groups.has(key)) groups.set(key,{root,kind,through:0,bypass:0});
        const through = nodes.some((node,k) => k > 0 &&
          canonical(nodes[k-1]) === canonical(selectedEdge.parent) && canonical(node) === canonical(selectedEdge.child));
        groups.get(key)[through ? 'through' : 'bypass']++;
        if (!through) routes.push(view.sides[j].routes[i]);
      });
      const rows = [...versions.keys()].sort().map(reachedVersionSha256 => {
        const {groups,routes} = versions.get(reachedVersionSha256);
        const roots = [...groups.keys()].sort().map(key => groups.get(key));
        const through = roots.reduce((sum,r) => sum+r.through,0);
        return {reachedVersionSha256,through,bypass:routes.length,remainingDeclaredPath:routes.length>0,roots};
      });
      expected[side] = {...metadata[side],versions:rows};
      return rows.map(row => ({...row,routes:versions.get(row.reachedVersionSha256).routes}));
    });
    requireFlow(canonical(expected) === canonical(impact));
    view.rows.forEach((row,i) => { row.bypasses = i === index ? builds : null; });
  }

  function commonEdgeVersions(page, result) {
    const sides = ['before','after'];
    const versions = [...new Set(sides.flatMap(side =>
      page[side].paths.map(({nodes}) => nodes[nodes.length-1].versionSha256)))].sort();
    const expected = {...page,runtimeImpact:'unknown'};
    for (const side of sides) {
      const {paths,...metadata} = page[side];
      const rows = versions.map(reachedVersionSha256 => {
        const chains = paths.map(path => path.nodes).filter(nodes =>
          nodes[nodes.length-1].versionSha256 === reachedVersionSha256);
        if (!chains.length) return {reachedVersionSha256,status:'not_observed'};
        const pairs = nodes => nodes.slice(1).map((child,i) => ({parent:nodes[i],child}));
        let commonEdges = pairs(chains[0]);
        for (const chain of chains.slice(1)) {
          const present = new Set(pairs(chain).map(edge => canonical(edge)));
          commonEdges = commonEdges.filter(edge => present.has(canonical(edge)));
        }
        const status = chains.some(chain => chain.length === 1) ? 'direct' :
          commonEdges.length ? 'common' : 'no_common_edge';
        return {reachedVersionSha256,status,pathCount:chains.length,commonEdges};
      });
      expected[side] = {...metadata,versions:rows};
    }
    requireFlow(canonical(expected) === canonical(result));
    return versions.map((version,i) => ({version,builds:sides.map(side => expected[side].versions[i])}));
  }

  function cutAssetComparison(paths, common, result) {
    commonEdgeVersions(paths,common);
    const {selectedSide,selectedVersionSha256,selectedCut} = result;
    requireFlow(['before','after'].includes(selectedSide) &&
      common[selectedSide].versions.some(v => v.reachedVersionSha256 === selectedVersionSha256 &&
        v.commonEdges?.some(edge => canonical(edge) === canonical(selectedCut))));
    const expected = {...common,selectedSide,selectedVersionSha256,selectedCut};
    for (const side of ['before','after']) {
      const versions = common[side].versions.map(row => {
        if (row.status === 'not_observed') return row;
        const {reachedVersionSha256,pathCount} = row;
        const through = paths[side].paths.filter(({nodes}) =>
          nodes[nodes.length-1].versionSha256 === reachedVersionSha256 &&
          nodes.some((child,i) => i && canonical({parent:nodes[i-1],child}) === canonical(selectedCut))).length;
        const bypass = pathCount-through;
        return {reachedVersionSha256,pathCount,through,bypass,declarationStatus:row.status,
          status:!through ? 'not_traversed' : bypass ? 'partial_bypass' : 'required'};
      });
      expected[side] = {...common[side],versions};
    }
    requireFlow(canonical(expected) === canonical(result));
    return expected;
  }

  function cutContactLines(cut,page) {
    requireFlow(page.origin === 'synthetic');
    if (page.status !== 'complete') {
      if (page.status === 'restricted') return ['담당 정보 조회 권한이 제한되었습니다.'];
      const notices = {contact_gap:'담당 기록이 부족합니다.',late_contact:'조사 시점 이후에 수집한 담당 기록입니다.',
        conflicting_cut_contacts:'담당 기록이 서로 다릅니다.',unverified_cut_assets:'배포 또는 자산이 일치하지 않습니다.'};
      requireFlow(Object.hasOwn(notices,page.reason));
      return [notices[page.reason]+' 인계 대상은 미확인입니다.'];
    }
    const {contacts,serviceTeamChange,assetOwnerChange} = page;
    for (const key of ['knownAt','selectedCut','serviceSha256'])
      requireFlow(canonical(page[key]) === canonical(cut[key]));
    requireFlow(['actualOwnership','execution','runtimeImpact','causation'].every(k => page[k] === 'unknown'));
    const sides = ['before','after'].filter(s => cut[s].versions.some(v => v.status === 'required'));
    requireFlow(sides.length && canonical(Object.keys(contacts).sort()) === canonical([...sides].sort()));
    const lines = [], summary = [];
    for (const [role,key,label,change] of [['serviceTeams','teamSha256','서비스 담당 팀',serviceTeamChange],
      ['assetOwners','ownerSha256','자산 소유자',assetOwnerChange]]) {
      const ids = [];
      for (const side of sides) {
        const entry = contacts[side], {call,versions} = cut[side];
        const required = versions.filter(v => v.status === 'required').map(v => v.reachedVersionSha256);
        requireFlow(canonical(entry.call) === canonical(call) && canonical(entry.requiredVersions) === canonical(required));
        const refs = entry[role];
        requireFlow(Array.isArray(refs) && refs.length && refs.length <= 100);
        lines.push((side === 'before' ? '첫 실패' : '재실패')+' · '+label+' '+refs[0][key]);
        for (const ref of refs) {
          requireFlow(digestValid(ref[key]) && ref[key] === refs[0][key] && digestValid(ref.sourceSha256) &&
            [ref.validFrom,ref.validUntil,ref.collectedAt].every(Number.isSafeInteger) &&
            ref.validFrom <= call.occurredAt && call.occurredAt < ref.validUntil && ref.collectedAt <= cut.knownAt);
          if (role === 'assetOwners') requireFlow(['observed','declared'].includes(ref.kind));
          lines.push(label+' 출처 '+ref.sourceSha256);
        }
        ids.push(refs[0][key]);
      }
      requireFlow(change === (ids.length < 2 ? 'unknown' : ids[0] === ids[1] ? 'unchanged' : 'changed'));
      summary.push(label+' · '+({unknown:'변경 미확인',unchanged:'유지',changed:'변경'})[change]);
    }
    return [...summary,'필수 통과로 확인된 빌드의 신고 기록입니다. 실제 소유권은 미확인입니다.',...lines];
  }

  const siblingKey = (side,candidate) => side+':'+candidate.deploymentSha256;

  function siblingSpanDetails(requests,page) {
    requireFlow(page.origin === 'synthetic');
    if (page.status === 'restricted') return '호출 구간 조회 권한이 제한되었습니다.';
    const notices = {sibling_span_gap:'호출 구간 수집에 공백이 있습니다.',
      late_sibling_span:'조사 시점 이후에 수집된 호출입니다.',
      unmatched_span_binding:'호출의 자산 세대 또는 요청이 일치하지 않습니다.',
      conflicting_sibling_span:'호출 구간 기록이 상충합니다.',
      unverified_sibling_requests:'요청 근거가 일치하지 않습니다.'};
    if (!['complete','empty'].includes(page.status)) {
      requireFlow(Object.hasOwn(notices,page.reason));
      return notices[page.reason];
    }
    // Strip only the added fields and compare every deployment and request with the saved page.
    const projection = {...page,status:requests.status,deployments:page.deployments.map(row => ({
      ...row,references:row.references.map(({spans,spanStatus,...ref}) => ref)
    }))};
    requireFlow(canonical(projection) === canonical(requests));
    const groups = new Map(), seen = new Map(), repeated = new Map();
    const ns = n => BigInt(n)*1000000000n;
    for (const row of page.deployments) {
      const cards = [];
      for (const ref of row.references) {
        const {spans,spanStatus,sourceSha256,referenceSha256,occurredAt} = ref;
        requireFlow(Array.isArray(spans) && spans.length <= 100 && spanStatus === (spans.length ? 'complete' : 'empty'));
        const key = sourceSha256+':'+referenceSha256;
        requireFlow(!repeated.has(key) || repeated.get(key) === canonical(spans));
        repeated.set(key,canonical(spans));
        const local = new Set(), lines = ['요청 '+referenceSha256+' · 출처 '+sourceSha256];
        for (const span of spans) {
          const {startUnixNano:a,endUnixNano:b,collectedAt,error,operationSha256,sourceSha256:source,referenceSha256:id} = span;
          const pin = source+':'+id, identity = canonical([key,span]);
          requireFlow([source,id,operationSha256].every(digestValid) && typeof error === 'boolean' &&
            [a,b].every(t => typeof t === 'string' && /^(0|[1-9][0-9]{0,24})$/.test(t)) &&
            Number.isSafeInteger(collectedAt) && collectedAt <= page.knownAt &&
            ns(occurredAt) <= BigInt(a) && BigInt(a) <= BigInt(b) && BigInt(b) <= ns(collectedAt) &&
            BigInt(b) < ns(row.endExclusive) && !local.has(pin) && (!seen.has(pin) || seen.get(pin) === identity));
          local.add(pin);
          seen.set(pin,identity);
          lines.push((error ? '오류 기록 있음' : '오류 기록 없음')+' · '+a+'–'+b+' (유닉스 나노초) · 수집 '+collectedAt+'초',
            '작업 '+operationSha256,'호출 '+id+' · 출처 '+source);
        }
        cards.push({title:occurredAt+'초 '+(ref.outcome === 'success' ? '성공' : '실패')+' 요청 · 호출 '+spans.length+
          '건 · 오류 기록 '+spans.filter(s => s.error).length+'건',lines});
      }
      groups.set(siblingKey(row.side,row),cards);
    }
    requireFlow(seen.size <= 100 && (page.status === 'empty') === (seen.size === 0));
    return groups;
  }

  function contactRegister(lines,group,owner,selectedCall,knownAt) {
    const label = owner ? '자산 소유권 주장' : '서비스 담당 팀';
    if (group.status === 'partial') {
      fields(group,'reason status');
      const notice = new Map([['contact_gap','수집 누락'],['late_contact','조사 시각 이후 수집'],
        ['contact_limit','표시 한도 초과']]).get(group.reason);
      requireFlow(notice);
      lines.push(label+' · '+notice);
      return;
    }
    fields(group,'count references status');
    const subjects = new Set(), seen = new Set();
    requireFlow(Array.isArray(group.references) && group.count === group.references.length && group.count <= 50);
    const rows = [];
    for (const row of group.references) {
      fields(row,owner ? 'collectedAt kind ownerSha256 sourceSha256 validFrom validUntil' :
        'collectedAt sourceSha256 teamSha256 validFrom validUntil');
      const subject = owner ? row.ownerSha256 : row.teamSha256;
      const {validFrom,validUntil,collectedAt,sourceSha256} = row;
      requireFlow(digestValid(subject) && digestValid(sourceSha256) && !seen.has(canonical(row)) &&
        (!owner || ['observed','declared'].includes(row.kind)) &&
        [validFrom,validUntil,collectedAt].every(t => Number.isSafeInteger(t) && t >= 0) &&
        validFrom <= selectedCall.occurredAt && selectedCall.occurredAt < validUntil && collectedAt <= knownAt);
      subjects.add(subject);
      seen.add(canonical(row));
      rows.push((owner ? (row.kind === 'observed' ? '관측' : '신고')+' 소유자' : '담당 팀')+' 지문 '+subject,
        '출처 지문 '+sourceSha256,'유효 기간 '+validFrom+' 이상 '+validUntil+' 미만 · 수집 시각 '+collectedAt);
    }
    requireFlow(group.status === (subjects.size > 1 ? 'conflict' : subjects.size ? 'reported' : 'empty'));
    lines.push(label+' · '+(subjects.size > 1 ? '상충 ' : '확인된 ')+group.count+'건',...rows);
  }

  function successorOwnerDetails(page,result) {
    requireFlow(result.origin === 'synthetic');
    const limit = '실제 소유권과 서비스 담당 팀은 미확인입니다.';
    if (result.status === 'restricted') return {notice:'자산 소유자 기록 조회 권한이 제한되었습니다. '+limit};
    if (result.status !== 'reported') {
      const notice = new Map([
        ['partial/missing_successor_owner','요청 당시 유효한 자산 소유자 기록이 없습니다.'],
        ['partial/contact_gap','자산 소유자 기록 수집에 공백이 있습니다.'],
        ['partial/contact_limit','자산 소유자 기록이 표시 한도를 넘었습니다.'],
        ['partial/contact_scope_mismatch','자산 소유자 기록의 범위가 일치하지 않습니다.'],
        ['partial/late_contact','조사 시점 이후에 수집된 소유자 기록입니다.'],
        ['conflict/conflicting_successor_owners','자산 소유자 기록이 상충합니다.'],
        ['unknown/unverified_successor','후속 배포 근거가 일치하지 않습니다.'],
        ['empty/no_first_request_failure','첫 요청에서 실패가 확인되지 않았습니다.']
      ]).get(result.status+'/'+result.reason);
      requireFlow(notice);
      return {notice:notice+' '+limit};
    }
    const {firstRequest,knownAt,successor,serviceSha256} = page;
    const {assetOwners,actualOwnership,serviceTeam,status,origin,...pins} = result;
    requireFlow(firstRequest.outcome === 'failure' && serviceTeam === 'unknown' && actualOwnership === 'unknown' &&
      canonical(pins) === canonical({firstRequest,knownAt,successor,serviceSha256}));
    const lines = [limit];
    contactRegister(lines,{status,references:assetOwners,count:assetOwners.length},true,firstRequest,knownAt);
    return {lines};
  }

  function successorTeamDetails(page,owners,result) {
    requireFlow(result.origin === 'synthetic');
    if (result.status !== 'reported') {
      const notice = result.status === 'restricted' ? '담당 기록 조회 권한이 제한되었습니다.' : new Map([
        ['partial/missing_successor_team','요청 당시 유효한 담당 팀 기록이 없습니다.'],
        ['partial/contact_gap','담당 기록 수집에 공백이 있습니다.'],
        ['partial/contact_limit','담당 기록이 표시 한도를 넘었습니다.'],
        ['partial/contact_scope_mismatch','담당 기록의 범위가 일치하지 않습니다.'],
        ['partial/late_contact','조사 시점 이후에 수집된 담당 기록입니다.'],
        ['conflict/conflicting_successor_teams','담당 팀 기록이 상충합니다.'],
        ['unknown/unverified_successor_owners','자산 소유자 근거가 일치하지 않습니다.']
      ]).get(result.status+'/'+result.reason);
      requireFlow(notice);
      return {notice:notice+' 두 기록을 비교할 수 없습니다.'};
    }
    const {serviceTeams,identifierComparison,serviceTeam,...shared} = result;
    requireFlow(serviceTeam === 'reported' && owners.status === 'reported' &&
      canonical({...shared,serviceTeam:'unknown'}) === canonical(owners));
    const owner = successorOwnerDetails(page,owners);
    const lines = [];
    contactRegister(lines,{status:'reported',references:serviceTeams,count:serviceTeams.length},
      false,page.firstRequest,page.knownAt);
    const same = serviceTeams[0].teamSha256 === owners.assetOwners[0].ownerSha256;
    requireFlow(identifierComparison === (same ? 'same' : 'different'));
    lines.unshift('담당 팀과 자산 소유자의 식별자가 '+(same ? '같습니다.' : '다릅니다.')+' 실제 소유권은 미확인입니다.');
    lines.push(...owner.lines.slice(1));
    return {lines};
  }

  function handoffDetails(page,owners,teams,result,change) {
    if (change !== undefined) {
      requireFlow(change.origin === 'synthetic');
      if (change.status !== 'reported') {
        const reason = change.status === 'restricted' ? '소유자 기록 조회 권한이 제한되었습니다.' : new Map([
          ['partial/missing_retired_owner','교체 전 요청 당시 유효한 소유자 기록이 없습니다.'],
          ['partial/contact_gap','소유자 기록 수집에 공백이 있습니다.'],
          ['partial/contact_limit','소유자 기록이 표시 한도를 넘었습니다.'],
          ['partial/contact_scope_mismatch','소유자 기록의 범위가 일치하지 않습니다.'],
          ['partial/late_contact','조사 시점 이후에 수집된 소유자 기록입니다.'],
          ['conflict/conflicting_retired_owners','교체 전 소유자 기록이 상충합니다.'],
          ['unknown/unverified_handoff','담당 팀 비교 근거가 일치하지 않습니다.']
        ]).get(change.status+'/'+change.reason);
        requireFlow(reason);
        return {notice:reason+' 두 요청의 담당 팀과 자산 소유자를 비교할 수 없습니다.'};
      }
      const {actualOwnership,ownerComparison,retiredOwners,successorOwners,...handoff} = change;
      requireFlow(actualOwnership === 'unknown' && canonical(handoff) === canonical(result) &&
        canonical(successorOwners) === canonical(owners.assetOwners));
    }
    requireFlow(result.origin === 'synthetic');
    if (teams.status !== 'reported') return successorTeamDetails(page,owners,teams);
    if (result.status !== 'reported') {
      const notice = result.status === 'restricted' ? '담당 기록 조회 권한이 제한되었습니다.' : new Map([
        ['partial/missing_retired_team','교체 전 요청 당시 유효한 담당 팀 기록이 없습니다.'],
        ['partial/contact_gap','담당 기록 수집에 공백이 있습니다.'],
        ['partial/contact_limit','담당 기록이 표시 한도를 넘었습니다.'],
        ['partial/contact_scope_mismatch','담당 기록의 범위가 일치하지 않습니다.'],
        ['partial/late_contact','조사 시점 이후에 수집된 담당 기록입니다.'],
        ['conflict/conflicting_retired_teams','교체 전 담당 팀 기록이 상충합니다.'],
        ['unknown/unverified_successor_teams','교체 후 담당 팀 근거가 일치하지 않습니다.']
      ]).get(result.status+'/'+result.reason);
      requireFlow(notice);
      return {notice:notice+' 두 요청의 담당 팀을 비교할 수 없습니다.'};
    }
    successorTeamDetails(page,owners,teams);
    const {retiredTeams,successorTeams,teamComparison,...shared} = result;
    const {serviceSha256,selectedFailure,firstRequest,retired,successor,knownAt} = page;
    requireFlow(canonical(shared) === canonical({origin:'synthetic',status:'reported',serviceSha256,
      selectedFailure,firstRequest,retired,successor,knownAt,actualHandoff:'unknown',causation:'unknown'}) &&
      canonical(successorTeams) === canonical(teams.serviceTeams));
    const lines = [];
    for (const [label,request,deployment,references,claims] of [
      ['교체 전 선택한 실패 요청',selectedFailure,retired,retiredTeams,change?.retiredOwners],
      ['교체 후 첫 실패 요청',firstRequest,successor,successorTeams,change?.successorOwners]]) {
      lines.push(label+' · '+request.occurredAt+'초 · 요청 '+request.referenceSha256,
        '배포 지문 '+deployment.deploymentSha256);
      contactRegister(lines,{status:'reported',references,count:references.length},false,request,knownAt);
      if (change) {
        lines.push('자산 지문 '+deployment.assetSha256,'자산 세대 지문 '+deployment.generationSha256);
        contactRegister(lines,{status:'reported',references:claims,count:claims.length},true,request,knownAt);
      }
    }
    const same = retiredTeams[0].teamSha256 === successorTeams[0].teamSha256;
    requireFlow(teamComparison === (same ? 'same' : 'changed'));
    if (change) {
      const sameOwner = change.retiredOwners[0].ownerSha256 === change.successorOwners[0].ownerSha256;
      requireFlow(change.ownerComparison === (sameOwner ? 'same' : 'changed'));
      const summary = same ? (sameOwner ? '담당 팀과 자산 소유자 기록이 모두 같습니다.' : '자산 소유자 기록만 다릅니다.') :
        (sameOwner ? '담당 팀 기록만 다릅니다.' : '담당 팀과 자산 소유자 기록이 모두 다릅니다.');
      return {lines:[summary+' 실제 소유권과 업무 인계, 장애 원인은 미확인입니다.',...lines]};
    }
    lines.unshift('두 요청에 기록된 담당 팀이 '+(same ? '같습니다.' : '다릅니다.')+' 실제 인계와 장애 원인은 미확인입니다.');
    return {lines};
  }

  function recurrenceDetails(base, report) {
    requireFlow(report.origin === 'synthetic');
    if (!['complete','empty'].includes(report.status)) {
      const notice = report.status === 'restricted' ? '사건 유형 조회 권한이 제한되었습니다.' : new Map([
        ['partial/recurrence_gap','사건 수집에 공백이 있습니다.'],
        ['partial/late_event_type','조사 시점 이후에 분류된 사건입니다.'],
        ['partial/event_binding_mismatch','사건의 자산 세대나 실행 범위가 일치하지 않습니다.'],
        ['unknown/unverified_owner_change','교체 전후 담당 기록이 일치하지 않습니다.'],
        ['unknown/missing_event_type','사건 유형을 알 수 없습니다.'],
        ['unknown/incomparable_event_types','유형 분류 출처가 다릅니다.'],
        ['unknown/reused_retired_event','교체 전 사건 참조가 재사용되었습니다.'],
        ['unknown/unverified_selected_event','선택한 사건이 일치하지 않습니다.'],
        ['unknown/unchanged_asset_generation','동일한 자산 세대입니다.'],
        ['conflict/conflicting_event_type','사건 분류 기록이 상충합니다.']
      ]).get(report.status+'/'+report.reason);
      requireFlow(notice);
      return {notice:notice+' 사건 유형 비교를 보류합니다.'};
    }
    const {selectedEvent:before,successorEvents:after,retired,successor} = report;
    const {typeSha256,typeSourceSha256,classifiedAt,...event} = before;
    requireFlow(['knownAt','serviceSha256','selectedFailure','firstRequest','retired','successor']
      .every(k => canonical(report[k]) === canonical(base[k])) &&
      canonical(event) === canonical(base.selectedEvent) && base.firstRequest.outcome === 'failure' &&
      (retired.assetSha256 !== successor.assetSha256 || retired.generationSha256 !== successor.generationSha256) &&
      report.sameEvent === 'unknown' && report.causation === 'unknown' &&
      Array.isArray(after) && after.length <= 100 && (report.status === 'empty') === !after.length);
    const same = after.some(row => row.typeSha256 === typeSha256);
    requireFlow(report.typeComparison === (same ? 'same' : after.length ? 'different' : 'none'));
    const lines = [same ? '같은 유형의 사건이 다시 관측되었습니다.' :
      after.length ? '교체 후에는 다른 유형의 사건만 관측되었습니다.' : '교체 후 첫 실패 요청 시점에 관측된 사건은 0건입니다.',
      '동일 사건 여부와 장애 원인은 미확인입니다.'];
    const seen = new Set();
    for (const [i,row] of [before,...after].entries()) {
      const request = i ? base.firstRequest : base.selectedFailure;
      const key = row.sourceSha256+':'+row.referenceSha256;
      requireFlow(!seen.has(key) && row.typeSourceSha256 === typeSourceSha256 &&
        [row.sourceSha256,row.referenceSha256,row.typeSha256,row.typeSourceSha256].every(v => digestValid(v)) &&
        [row.validFrom,row.validUntil,row.knownAt,row.classifiedAt].every(Number.isSafeInteger) &&
        0 <= row.validFrom && row.validFrom <= request.occurredAt && request.occurredAt < row.validUntil &&
        row.validFrom <= row.knownAt && row.knownAt <= row.classifiedAt && row.classifiedAt <= base.knownAt);
      seen.add(key);
      lines.push((i ? '교체 후' : '교체 전')+' · 요청 '+request.referenceSha256+' · 자산 세대 '+(i ? successor : retired).generationSha256,
        '사건 '+row.referenceSha256+' · 출처 '+row.sourceSha256,
        '유형 '+row.typeSha256+' · 분류 출처 '+row.typeSourceSha256,
        '유효 기간 '+row.validFrom+'초 이상 '+row.validUntil+'초 미만 · 인지 '+row.knownAt+'초 · 분류 '+row.classifiedAt+'초');
    }
    return {lines};
  }

  function executionLines(paths, lineage, page, requests) {
    requireFlow(paths.origin === 'synthetic');
    if (!paths.prior && !paths.following) {
      const message = paths.status === 'restricted' ? '실행 경로 조회 권한이 제한되었습니다.' : new Map([
        ['unknown/independent_request','독립 요청은 재시도 실행 경로와 비교하지 않습니다.'],
        ['unknown/missing_retry_evidence','재시도 근거가 없어 실행 경로를 확인할 수 없습니다.'],
        ['unknown/unverified_retry_lineage','재시도 관계와 실행 근거가 일치하지 않습니다.'],
        ['partial/execution_mapping_gap','실행 경로가 일부만 수집되었습니다.'],
        ['conflict/ambiguous_execution_path','실행 경로가 상충합니다.']
      ]).get(paths.status+'/'+paths.reason);
      requireFlow(message);
      return [message];
    }
    const {prior:a,following:b,knownAt} = paths;
    requireFlow(lineage.relation === 'retry' && paths.status === lineage.status && knownAt === lineage.knownAt &&
      paths.serviceSha256 === page.serviceSha256 && digestValid(paths.serviceSha256) &&
      paths.causation === 'unknown' && paths.recovery === 'unknown' &&
      paths.buildChanged === (a.buildIdentitySha256 !== b.buildIdentitySha256) &&
      paths.deploymentChanged === (a.deploymentSha256 !== b.deploymentSha256) &&
      paths.assetChanged === (a.assetSha256 !== b.assetSha256 || a.generationSha256 !== b.generationSha256));
    const lines = [(paths.buildChanged ? '빌드 변경' : '동일 빌드')+' · '+
      (paths.deploymentChanged ? '배포 변경' : '동일 배포')+' · '+
      (a.generationSha256 !== b.generationSha256 ? '자산 세대 변경' : paths.assetChanged ? '자산 변경' : '동일 자산과 세대')+
      ' · 장애 원인과 복구는 미확인입니다.'];
    for (const [i,q] of [a,b].entries()) {
      const end = i ? lineage.following : lineage.prior;
      requireFlow(['generationSha256','referenceSha256','sourceSha256','outcome','occurredAt'].every(k=>q[k] === end[k]) &&
        q.collectedAt === requests[i].collectedAt &&
        [q.buildIdentitySha256,q.deploymentSha256,q.workloadSha256,q.assetSha256,q.linkSourceSha256,q.assetSourceSha256].every(digestValid) &&
        [q.validFrom,q.validUntil,q.linkKnownAt,q.assetKnownAt].every(Number.isSafeInteger) &&
        q.validFrom <= q.occurredAt && q.occurredAt < q.validUntil && q.linkKnownAt <= knownAt && q.assetKnownAt <= knownAt);
      lines.push(q.occurredAt+'초 '+(i ? '재시도' : '선행 실패')+' · 빌드 '+q.buildIdentitySha256+
        ' · 배포 '+q.deploymentSha256+' · 워크로드 '+q.workloadSha256+' · 자산 '+q.assetSha256,
        '유효 구간 '+q.validFrom+'초 이상 '+q.validUntil+'초 미만 · 배포 연결 출처 '+q.linkSourceSha256+
        ' (인지 '+q.linkKnownAt+'초) · 자산 출처 '+q.assetSourceSha256+' (인지 '+q.assetKnownAt+'초)');
    }
    return lines;
  }

  function versionLines(v,paths,withCalls=false) {
    requireFlow(v.origin === 'synthetic');
    if (!v.prior && !v.following) {
      const notice = v.status === 'restricted' ? '패키지 목록 조회 권한이 제한되었습니다.' : new Map([
        ['partial/inventory_gap','패키지 목록 수집에 공백이 있습니다.'],
        ['partial/missing_inventory','패키지 목록이 누락되었습니다.'],
        ['partial/late_inventory','조사 시점 이후에 확인한 패키지 목록입니다.'],
        ['conflict/conflicting_inventory','패키지 목록이 상충합니다.'],
        ['unknown/unverified_execution_paths','패키지 목록과 실행 경로가 일치하지 않습니다.'],
        ['unknown/missing_package_identity','패키지 식별 정보가 없습니다.']
      ]).get(v.status+'/'+v.reason);
      requireFlow(notice);
      return [notice];
    }
    requireFlow(v.status === 'complete' && paths.status === v.status && v.knownAt === paths.knownAt &&
      v.buildChanged === paths.buildChanged && v.assetChanged === paths.assetChanged &&
      [v.namespaceSha256,v.nameSha256,v.executionPathsSha256].every(digestValid) &&
      [v.execution,v.causation,v.recovery].every(x=>x === 'unknown'));
    const lines = ['패키지 이름 지문 '+v.nameSha256+' · 네임스페이스 지문 '+v.namespaceSha256];
    for (const side of ['prior','following']) {
      const row = v[side], path = paths[side], versions = row.versionsSha256;
      requireFlow(row.referenceSha256 === path.referenceSha256 && row.buildIdentitySha256 === path.buildIdentitySha256 &&
        Array.isArray(versions) && versions.length <= 50 && row.included === !!versions.length &&
        versions.every((x,i)=>digestValid(x) && (!i || versions[i-1] < x)) &&
        Array.isArray(row.inventories) && row.inventories.length && row.inventories.length <= 50);
      lines.push((side === 'prior' ? '선행 실패' : '재시도')+' · 빌드 '+row.buildIdentitySha256+
        (row.included ? ' · 버전 지문 '+versions.join(', ') : ' · 목록에 없음'));
      for (const source of row.inventories) {
        requireFlow(digestValid(source.sourceSha256) && Number.isSafeInteger(source.knownAt) &&
          source.knownAt >= 0 && source.knownAt <= v.knownAt);
        lines.push('목록 출처 '+source.sourceSha256+' (인지 '+source.knownAt+'초)');
      }
    }
    const a = v.prior.versionsSha256, b = v.following.versionsSha256;
    const same = canonical(a) === canonical(b);
    requireFlow((same || v.buildChanged) && v.change === (!a.length ? (b.length ? 'added' : 'absent') :
      !b.length ? 'removed' : same ? 'unchanged' : 'version_changed'));
    const label = {added:'재시도에만 포함',removed:'선행 실패에만 포함',absent:'두 목록 모두 미포함',
      unchanged:'버전 유지',version_changed:'버전 변경'}[v.change];
    return ['패키지 비교 · '+label+' · '+(withCalls ? '' : '실제 호출과 ')+'장애 원인, 복구 여부는 미확인입니다.',...lines];
  }

  function claimLines(owner,access,page,lines) {
    requireFlow(owner.status === 'reported' && digestValid(owner.teamSha256) && Array.isArray(owner.claims) &&
      owner.claims.length > 0 && owner.claims.length <= 100);
    for (const {validFrom,validUntil,knownAt,sourceSha256} of owner.claims) {
      requireFlow([validFrom,validUntil,knownAt].every(Number.isSafeInteger) && validFrom >= 0 && validFrom <= access.startedAt &&
        validUntil >= access.endedAt && knownAt >= 0 && knownAt <= page.knownAt && digestValid(sourceSha256));
      lines.push('유효 기간 '+validFrom+'–'+validUntil+'초 · 인지 '+knownAt+'초 · 담당 출처 '+sourceSha256);
    }
  }

  async function targetSuccessorLines(group,teams,targets) {
    requireFlow(canonical(group.actual) === canonical({origin:'recorded',status:'unknown',reason:'missing_scope'}));
    const page = group.converging;
    requireFlow(page.origin === 'synthetic');
    if (page.status !== 'complete') {
      fields(page,page.status === 'restricted' ? 'origin status' : 'origin reason status');
      const notice = page.status === 'restricted' ? '업무 이관 내역을 조회할 권한이 없습니다.' : new Map([
        ['partial/transfer_gap','업무 이관 이력 수집에 공백이 있습니다.'],
        ['partial/late_transfer','업무 이관 정보를 조사 시점 이후에 확인했습니다.'],
        ['partial/predecessor_mismatch','업무를 넘긴 팀이 당시 담당 팀과 다릅니다.'],
        ['partial/transfer_scope_mismatch','업무 이관 기록의 적용 범위가 다릅니다.'],
        ['conflict/overlapping_transfers','유효 기간이 겹치는 업무 이관 기록이 있습니다.'],
        ['unknown/unverified_component_teams','이관 기록과 대조할 담당 팀 근거가 다릅니다.']
      ]).get(page.status+'/'+page.reason);
      requireFlow(notice);
      return {notice};
    }
    fields(page,'causation componentTeamsSha256 following investigationAt origin prior recovery status');
    const at = page.investigationAt;
    requireFlow(teams.status === 'complete' && Number.isSafeInteger(at) && at >= teams.knownAt &&
      page.causation === 'unknown' && page.recovery === 'unknown' &&
      page.componentTeamsSha256 === await sha256(new TextEncoder().encode(recurrenceText(teams))));
    const lines = ['합성 예제 · 조사 시점 '+at+'초(Unix 시간) · 실측은 조회 범위가 없어 이관 여부를 확인할 수 없습니다.'];
    for (const side of ['prior','following']) {
      const row = page[side], before = teams[side];
      fields(row,'observation requestReferenceSha256 successors');
      requireFlow(row.requestReferenceSha256 === before.requestReferenceSha256 && row.observation === before.observation &&
        Array.isArray(row.successors) && row.successors.length === before.teams.length);
      lines.push((side === 'prior' ? '선행 실패' : '재시도')+' · 요청 '+row.requestReferenceSha256);
      if (!row.successors.length) lines.push('접근 미관측');
      row.successors.forEach((item,index)=>{
        const team = before.teams[index], access = targets[side].accesses[index];
        fields(item,'accessReferenceSha256 accessSourceSha256 asset callReferenceSha256 callSourceSha256 deployment');
        requireFlow(item.accessReferenceSha256 === team.assetOwner.accessReferenceSha256 &&
          item.accessSourceSha256 === team.assetOwner.accessSourceSha256 &&
          item.callReferenceSha256 === team.callReferenceSha256 && item.callSourceSha256 === team.callSourceSha256);
        lines.push('접근 '+(index+1)+' · 참조 '+item.accessReferenceSha256);
        for (const [role,label] of [['deployment','배포'],['asset','자산']]) {
          const owner = team[role+'Owner'], transfer = item[role];
          if (owner.status === 'unregistered') {
            fields(transfer,'status');
            requireFlow(transfer.status === 'unknown');
            lines.push(label+' · 당시 담당 미등록 · 인수 팀 미확인');
            continue;
          }
          requireFlow(owner.status === 'reported' && digestValid(owner.teamSha256));
          lines.push(label+' · 당시 담당 팀 '+owner.teamSha256);
          if (transfer.status === 'unregistered') {
            fields(transfer,'status');
            lines.push(label+' · 이관 미등록 · 기존 팀이 계속 담당하는지는 알 수 없습니다.');
            continue;
          }
          fields(transfer,'knownAt predecessorSha256 sourceSha256 status teamSha256 validFrom validUntil');
          const {validFrom,validUntil,knownAt,teamSha256,sourceSha256} = transfer;
          requireFlow(transfer.status === 'reported' && transfer.predecessorSha256 === owner.teamSha256 &&
            digestValid(teamSha256) && teamSha256 !== owner.teamSha256 && digestValid(sourceSha256) &&
            [validFrom,validUntil,knownAt].every(t=>Number.isSafeInteger(t) && t >= 0) &&
            validFrom >= access.endedAt && validFrom <= at && at < validUntil && knownAt <= at);
          lines.push(label+' · 인수 팀 '+teamSha256,
            '유효 기간 '+validFrom+'초 이상 '+validUntil+'초 미만 · 인지 시각 '+knownAt+'초',
            '이관 출처 '+sourceSha256);
        }
        if (item.deployment.status === 'reported' && item.deployment.teamSha256 === item.asset.teamSha256)
          lines.push('배포와 자산의 인수 팀이 같습니다.');
      });
    }
    return {lines};
  }

  function targetTeamLines(page,owners,targets,paths) {
    requireFlow(page.origin === 'synthetic');
    if (!page.prior && !page.following) {
      const notice = page.status === 'restricted' ? '배포와 자산 담당 비교 권한이 제한되었습니다.' : new Map([
        ['partial/deployment_owner_gap','배포 담당 이력 수집에 공백이 있습니다.'],
        ['partial/late_deployment_owner','배포 담당 정보를 조사 시점 이후에 확인했습니다.'],
        ['partial/owner_boundary_during_access','접근 도중 배포 담당 기간이 바뀌었습니다.'],
        ['partial/deployment_owner_scope_mismatch','배포 담당 이력의 범위가 다릅니다.'],
        ['conflict/conflicting_deployment_owners','배포 담당 기록이 상충합니다.'],
        ['unknown/unverified_component_owners','비교에 사용한 자산 담당 근거가 다릅니다.']
      ]).get(page.status+'/'+page.reason);
      requireFlow(notice);
      return {notice};
    }
    requireFlow(page.status === 'complete' && page.knownAt === owners.knownAt && digestValid(page.componentOwnersSha256) &&
      page.causation === 'unknown' && page.recovery === 'unknown');
    const lines = ['합성 예제입니다. 실측은 조회 범위가 없어 담당 팀을 확인할 수 없습니다.'];
    for (const side of ['prior','following']) {
      const row = page[side], path = paths[side], target = targets[side];
      requireFlow(row.requestReferenceSha256 === path.referenceSha256 && row.serviceSha256 === paths.serviceSha256 &&
        ['deploymentSha256','workloadSha256','buildIdentitySha256'].every(key=>row[key] === path[key]) &&
        row.observation === target.observation && Array.isArray(row.teams) && row.teams.length === target.accesses.length);
      lines.push((side === 'prior' ? '선행 실패' : '재시도')+' · 요청 '+row.requestReferenceSha256,
        '배포 '+row.deploymentSha256+' · 빌드 '+row.buildIdentitySha256);
      if (!row.teams.length) lines.push('접근 미관측');
      row.teams.forEach(({assetOwner, deploymentOwner, relation, callReferenceSha256, callSourceSha256},index)=>{
        const access = target.accesses[index];
        requireFlow(callReferenceSha256 === access.callReferenceSha256 && callSourceSha256 === access.callSourceSha256 &&
          canonical(assetOwner) === canonical(owners[side].owners[index]));
        const expected = [assetOwner,deploymentOwner].some(o=>o.status === 'unregistered') ? 'unknown' :
          assetOwner.teamSha256 === deploymentOwner.teamSha256 ? 'same_team' : 'different_teams';
        requireFlow(relation === expected);
        lines.push('접근 '+(index+1)+' · '+({unknown:'담당 비교 미확인',same_team:'같은 팀',different_teams:'서로 다른 팀'})[relation],
          '호출 '+callReferenceSha256+' · 출처 '+callSourceSha256,'접근 참조 '+access.referenceSha256);
        for (const [label,owner] of [['배포',deploymentOwner],['자산',assetOwner]]) {
          if (owner.status === 'unregistered') {
            requireFlow(!('teamSha256' in owner) && !('claims' in owner));
            lines.push(label+' 담당 미등록');
          } else {
            lines.push(label+' 담당 팀 '+owner.teamSha256);
            claimLines(owner,access,page,lines);
          }
        }
      });
    }
    return {lines};
  }

  function ownerLines(page,targets) {
    requireFlow(page.origin === 'synthetic');
    if (!page.prior && !page.following) {
      const notice = page.status === 'restricted' ? '자산 담당 조회 권한이 제한되었습니다.' : new Map([
        ['partial/target_owner_gap','자산 담당 이력 수집에 공백이 있습니다.'],
        ['partial/late_target_owner','담당 정보를 조사 시점 이후에 확인했습니다.'],
        ['partial/owner_boundary_during_access','접근 도중 담당 기간이 바뀌었습니다.'],
        ['partial/target_owner_scope_mismatch','자산 담당 이력의 범위가 다릅니다.'],
        ['conflict/conflicting_target_owners','자산 담당 기록이 상충합니다.'],
        ['unknown/unverified_component_targets','담당 조회에 사용한 대상 근거가 다릅니다.']
      ]).get(page.status+'/'+page.reason);
      requireFlow(notice);
      return {notice};
    }
    requireFlow(page.status === 'complete' && page.knownAt === targets.knownAt && digestValid(page.componentTargetsSha256) &&
      [page.serviceTeam,page.causation,page.recovery].every(value=>value === 'unknown'));
    const lines = ['서비스 담당 팀은 미확인입니다.'];
    const [left,right] = ['prior','following'].map(side=>{
      const row = page[side], target = targets[side], teams = new Map();
      requireFlow(row.observation === target.observation && Array.isArray(row.owners) && row.owners.length === target.accesses.length);
      row.owners.forEach((owner,index)=>{
        const access = target.accesses[index], key = access.assetSha256+':'+access.generationSha256;
        requireFlow(owner.accessSourceSha256 === access.sourceSha256 && owner.accessReferenceSha256 === access.referenceSha256);
        const label = (side === 'prior' ? '선행 실패' : '재시도')+' · 접근 '+(index+1)+' · '+access.startedAt+'–'+access.endedAt+'초';
        if (owner.status === 'unregistered') {
          requireFlow(!('teamSha256' in owner) && !('claims' in owner));
          lines.push(label+' · 담당 미등록');
          teams.set(key,null);
          return;
        }
        teams.set(key,teams.has(key) && teams.get(key) !== owner.teamSha256 ? null : owner.teamSha256);
        lines.push(label+' · 자산 담당 팀 '+owner.teamSha256);
        claimLines(owner,access,page,lines);
      });
      return teams;
    });
    let relation = 'unknown';
    if (targets.relation === 'replaced') relation = 'target_replaced';
    else if (targets.relation === 'shared' && [...left.values(),...right.values()].every(Boolean))
      relation = [...left].every(([key,team])=>right.get(key) === team) ? 'same_team' : 'team_changed';
    requireFlow(page.relation === relation);
    lines.unshift({unknown:'담당 변경 여부를 확인할 수 없습니다.',same_team:'자산 담당 팀이 같습니다.',
      team_changed:'같은 자산 세대에서 담당 팀이 바뀌었습니다.',target_replaced:'대상이 교체되어 담당 변경으로 판단하지 않습니다.'}[relation]);
    return {lines};
  }

  function targetLines(page,calls) {
    requireFlow(page.origin === 'synthetic');
    if (!page.prior && !page.following) {
      const notice = page.status === 'restricted' ? '접근 대상 조회 권한이 제한되었습니다.' : new Map([
        ['partial/component_access_gap','대상 접근 기록 수집에 공백이 있습니다.'],
        ['partial/component_access_binding_mismatch','호출과 접근 기록이 일치하지 않습니다.'],
        ['partial/component_access_time_mismatch','접근 구간이나 인지 시각이 조사 범위를 벗어났습니다.'],
        ['conflict/conflicting_component_access','접근 기록이 상충합니다.'],
        ['unknown/unverified_component_calls','대상 조회에 사용한 호출 근거가 다릅니다.']
      ]).get(page.status+'/'+page.reason);
      requireFlow(notice);
      return {notice};
    }
    requireFlow(page.status === 'complete' && page.knownAt === calls.knownAt && digestValid(page.componentCallsSha256) &&
      page.causation === 'unknown' && page.recovery === 'unknown');
    const seen = new Set(), lines = [];
    const [left,right] = ['prior','following'].map(side=>{
      const row = page[side], request = calls[side], assets = new Set();
      requireFlow(row.referenceSha256 === request.referenceSha256 && Array.isArray(row.accesses) &&
        row.accesses.length + seen.size <= 100 && row.observation === (row.accesses.length ? 'observed' : 'unobserved'));
      lines.push((side === 'prior' ? '선행 실패' : '재시도')+' · '+(row.accesses.length ? '접근 '+row.accesses.length+'건' : '접근 미관측'));
      for (const entry of row.accesses) {
        const {assetSha256,generationSha256,sourceSha256,referenceSha256,startedAt,endedAt,knownAt} = entry;
        const call = request.calls.find(c=>c.referenceSha256 === entry.callReferenceSha256 && c.sourceSha256 === entry.callSourceSha256);
        const key = sourceSha256+':'+referenceSha256;
        requireFlow(call && !seen.has(key) && [assetSha256,generationSha256,sourceSha256,referenceSha256].every(digestValid) &&
          [startedAt,endedAt,knownAt].every(Number.isSafeInteger) && call.startedAt <= startedAt && startedAt < endedAt &&
          endedAt <= call.endedAt && endedAt <= knownAt && knownAt <= page.knownAt);
        seen.add(key);
        assets.add(assetSha256+':'+generationSha256);
        lines.push(startedAt+'–'+endedAt+'초 · 자산 '+assetSha256+' · 세대 '+generationSha256+' · 접근 출처 '+sourceSha256+
          ' · 참조 '+referenceSha256+' · 인지 '+knownAt+'초 · 호출 출처 '+call.sourceSha256+' · 호출 참조 '+call.referenceSha256);
      }
      return assets;
    });
    const common = [...left].filter(key=>right.has(key)).length;
    const relation = !left.size || !right.size ? 'unknown' : !common ? 'replaced' :
      common === left.size && common === right.size ? 'shared' : 'overlap';
    requireFlow(page.relation === relation);
    lines.unshift({unknown:'미관측 구간이 있어 비교할 수 없습니다.',shared:'대상 자산과 세대가 같습니다.',
      overlap:'대상 자산과 세대가 일부만 겹칩니다.',replaced:'접근 대상이 교체되었습니다.'}[relation]);
    return {lines};
  }

  function componentCallLines(page,versions,paths) {
    requireFlow(page.origin === 'synthetic');
    if (!page.prior && !page.following) {
      const notice = page.status === 'restricted' ? '호출 조회 권한이 제한되었습니다.' : new Map([
        ['partial/component_call_gap','호출 수집에 공백이 있습니다.'],
        ['partial/late_component_call','조사 시점 이후에 확인한 호출입니다.'],
        ['partial/component_call_binding_mismatch','요청과 호출의 연결 정보가 다릅니다.'],
        ['partial/component_version_mismatch','호출 버전이 목록과 다릅니다.'],
        ['partial/component_call_time_mismatch','호출 시각이 실행 구간과 맞지 않습니다.'],
        ['conflict/conflicting_component_call','호출 기록이 상충합니다.'],
        ['unknown/unverified_component_versions','호출 근거와 패키지 목록이 일치하지 않습니다.']
      ]).get(page.status+'/'+page.reason);
      requireFlow(notice);
      return {notice};
    }
    requireFlow(page.status === 'complete' && versions.status === page.status && page.knownAt === versions.knownAt &&
      digestValid(page.componentVersionsSha256) && page.causation === 'unknown' && page.recovery === 'unknown');
    const seen = new Set(), lines = [];
    for (const side of ['prior','following']) {
      const row = page[side], inventory = versions[side], path = paths[side];
      requireFlow(row.referenceSha256 === inventory.referenceSha256 && row.included === inventory.included &&
        Array.isArray(row.calls) && row.calls.length + seen.size <= 100 &&
        row.observation === (row.calls.length ? 'observed' : 'unobserved'));
      lines.push((side === 'prior' ? '선행 실패' : '재시도')+' · '+(row.calls.length ?
        '호출 관측 '+row.calls.length+'건' : row.included ? '빌드에 포함 · 호출 미관측' : '목록에 없음 · 호출 미관측'));
      for (const call of row.calls) {
        const {sourceSha256,referenceSha256,versionSha256,startedAt,endedAt,knownAt} = call;
        const key = sourceSha256+':'+referenceSha256;
        requireFlow(!seen.has(key) && digestValid(sourceSha256) && digestValid(referenceSha256) &&
          inventory.versionsSha256.includes(versionSha256) && [startedAt,endedAt,knownAt].every(Number.isSafeInteger) &&
          path.occurredAt <= startedAt && startedAt < endedAt && endedAt <= path.validUntil &&
          endedAt <= knownAt && knownAt <= page.knownAt);
        seen.add(key);
        lines.push(startedAt+'–'+endedAt+'초 · 버전 지문 '+versionSha256+' · 호출 출처 '+sourceSha256+
          ' · 참조 '+referenceSha256+' · 인지 '+knownAt+'초');
      }
    }
    return {lines};
  }

  function retryDetails(page,links,groups,paths,versions,componentCalls,targets,targetOwners,targetTeams,transfers) {
    const primary = links.converging;
    requireFlow(primary.origin === 'synthetic');
    if (!primary.relation) {
      const notice = primary.status === 'restricted' ? '재시도 관계 조회 권한이 제한되었습니다.' : new Map([
        ['unknown/missing_retry_evidence','재시도 근거가 없어 관계를 확인할 수 없습니다.'],
        ['unknown/late_retry_evidence','조사 시점 이후에 확인한 재시도 근거입니다.'],
        ['unknown/unverified_request_outcomes','재시도 근거와 요청 결과가 일치하지 않습니다.'],
        ['unknown/retry_endpoint_mismatch','재시도 양쪽의 요청을 확인할 수 없습니다.'],
        ['conflict/conflicting_retry_evidence','재시도 관계 기록이 상충합니다.']
      ]).get(primary.status+'/'+primary.reason);
      requireFlow(notice);
      return notice;
    }
    function locate(q) {
      const index = page.intervals.findIndex(row => row.generationSha256 === q.generationSha256 &&
        row.requests.some(r => ['referenceSha256','sourceSha256','occurredAt','outcome'].every(k => r[k] === q[k])));
      requireFlow(index >= 0);
      const request = page.intervals[index].requests.find(r =>
        r.sourceSha256 === q.sourceSha256 && r.referenceSha256 === q.referenceSha256);
      return {request,index};
    }
    const seen = new Set();
    for (const [row,kind] of [[primary,'retry'],[links.independent,'independent']]) {
      const {prior,following,evidence} = row;
      requireFlow(row.origin === 'synthetic' && row.status === page.status && row.relation === kind &&
        row.knownAt === page.knownAt && row.recovery === 'unknown' && row.causation === 'unknown' &&
        prior.outcome === 'failure' && prior.occurredAt < following.occurredAt &&
        Array.isArray(evidence) && evidence.length && evidence.length <= 100);
      const a = locate(prior), b = locate(following);
      requireFlow(a.request.operationSha256 === b.request.operationSha256);
      const pair = JSON.stringify([a.request,b.request]);
      requireFlow(!seen.has(pair));
      seen.add(pair);
      const label = kind === 'retry' ? '재시도' : '독립 요청';
      const title = prior.occurredAt+'초 실패 → '+following.occurredAt+'초 '+label;
      const lines = [prior,following].map((q,i) => (i ? label : '선행 실패')+' · '+
        (q.outcome === 'failure' ? '실패' : '성공')+' · 요청 '+q.referenceSha256+
        ' · 출처 '+q.sourceSha256+' · 자산 세대 '+q.generationSha256);
      for (const proof of evidence) {
        const key = proof.sourceSha256+':'+proof.referenceSha256;
        requireFlow(!seen.has(key) && digestValid(proof.sourceSha256) && digestValid(proof.referenceSha256) &&
          Number.isSafeInteger(proof.knownAt) && proof.knownAt >= Math.max(a.request.collectedAt,b.request.collectedAt) &&
          proof.knownAt <= page.knownAt);
        seen.add(key);
        lines.push('관계 인지 '+proof.knownAt+'초 · 관계 출처 '+proof.sourceSha256+' · 참조 '+proof.referenceSha256);
      }
      if (paths && kind === 'retry') lines.push(...executionLines(paths,row,page,[a.request,b.request]));
      const packages = versions && kind === 'retry' ? versionLines(versions,paths,!!componentCalls) : null;
      const calls = packages && componentCalls ? componentCallLines(componentCalls,versions,paths) : null;
      if (calls?.lines && targets) calls.targets = targetLines(targets,componentCalls);
      if (calls?.targets?.lines && targetOwners) calls.targets.owners = ownerLines(targetOwners,targets);
      if (calls?.targets?.owners?.lines && targetTeams)
        calls.targets.owners.roles = targetTeamLines(targetTeams,targetOwners,targets,paths);
      if (calls?.targets?.owners?.roles?.lines && transfers) calls.targets.owners.roles.transfers = transfers;
      (groups[a.index].links ??= []).push({title,lines,packages,calls});
    }
  }

  function intervalRequests(report,segments,page) {
    requireFlow(page.origin === 'synthetic');
    const {status,intervals,knownAt} = page;
    if (!intervals) {
      const notice = status === 'restricted' ? '구간별 요청 조회 권한이 제한되었습니다.' : new Map([
        ['partial/late_interval_request','조사 시점 이후에 수집한 요청이 있습니다.'],
        ['partial/request_register_gap','요청 수집 범위를 확인할 수 없습니다.'],
        ['partial/request_binding_mismatch','요청의 자산 세대나 실행 범위가 다릅니다.'],
        ['partial/request_outside_intervals','사건 구간 밖의 요청이 있습니다.'],
        ['conflict/conflicting_interval_request','같은 요청의 기록이 상충합니다.'],
        ['unknown/unverified_request_anchor','양쪽 실패 요청의 근거가 일치하지 않습니다.'],
        ['unknown/unverified_event_intervals','사건 구간의 근거가 일치하지 않습니다.']
      ]).get(status+'/'+page.reason);
      requireFlow(notice);
      return {notice};
    }
    requireFlow(Array.isArray(intervals) && intervals.length === segments.intervals.length &&
      knownAt === segments.knownAt && page.serviceSha256 === report.serviceSha256 &&
      page.recovery === 'unknown' && page.causation === 'unknown');
    const seen = new Set();
    let partial = segments.status !== 'complete';
    const groups = intervals.map((row,i) => {
      const event = segments.intervals[i];
      const {side,validFrom:start,validUntil:end,coverageSources:sources,requests} = row;
      requireFlow(start === event.validFrom && end === event.validUntil && side === event.side &&
        row.eventStatus === event.status && row.generationSha256 === report[side].generationSha256 &&
        Array.isArray(sources) && sources.length <= 100 && sources.every(digestValid) &&
        new Set(sources).size === sources.length && Array.isArray(requests) &&
        (row.status === 'gap' || (sources.length && row.status === (requests.length ? 'complete' : 'empty'))));
      const gap = row.status === 'gap';
      partial ||= gap;
      const state = {observed:'동종 사건 관측',unobserved:'동종 사건 미관측',gap:'사건 수집 공백'}[event.status];
      const count = gap ? '요청 수집 공백'+(requests.length ? ' · 확인된 요청 '+requests.length+'건' : '') :
        '요청 '+requests.length+'건';
      const title = start+'초 이상 '+end+'초 미만 · '+state+' · '+count;
      const lines = [(side === 'retired' ? '교체 전' : '교체 후')+' 자산 세대 '+row.generationSha256];
      if (sources.length) lines.push('요청 수집 출처 '+sources.join(' · '));
      for (const q of requests) {
        const key = q.sourceSha256+':'+q.referenceSha256;
        requireFlow(!seen.has(key) && seen.size < 100 &&
          [q.sourceSha256,q.referenceSha256,q.operationSha256].every(digestValid) &&
          ['success','failure'].includes(q.outcome) && Number.isSafeInteger(q.occurredAt) &&
          Number.isSafeInteger(q.collectedAt) && start <= q.occurredAt && q.occurredAt < end &&
          q.occurredAt <= q.collectedAt && q.collectedAt <= knownAt);
        seen.add(key);
        lines.push((q.outcome === 'success' ? '성공' : '실패')+' · 발생 '+q.occurredAt+'초 · 수집 '+q.collectedAt+'초',
          '요청 '+q.referenceSha256+' · 출처 '+q.sourceSha256);
      }
      return {title,lines};
    });
    for (const [anchor,row] of [[report.selectedFailure,intervals[0]],[report.firstRequest,intervals.at(-1)]])
      requireFlow(row.requests.some(q => q.operationSha256 === report.selectedFailure.operationSha256 &&
        ['sourceSha256','referenceSha256','occurredAt','collectedAt','outcome'].every(k => q[k] === anchor[k])));
    requireFlow(status === (partial ? 'partial' : 'complete'));
    return {groups};
  }

  function intervalDetails(report,page) {
    requireFlow(page.origin === 'synthetic');
    const {intervals,events,status,knownAt,typeSha256} = page;
    if (!intervals) {
      const notice = status === 'restricted' ? '구간 조회 권한이 제한되었습니다.' : new Map([
        ['empty/undefined','비교할 사건 구간이 없습니다.'],
        ['partial/late_event_type','조사 시점 이후에 분류되어 구간을 확인할 수 없습니다.'],
        ['partial/interval_gap','구간 수집 정보가 부족합니다.'],
        ['partial/event_binding_mismatch','구간의 자산 세대나 실행 범위가 다릅니다.'],
        ['unknown/unverified_recurrence','두 실패 요청의 사건 기록이 일치하지 않습니다.']
      ]).get(status+'/'+page.reason);
      requireFlow(notice);
      return {notice};
    }
    const {selectedEvent,successorEvents,retired,firstRequest,selectedFailure} = report;
    requireFlow(Array.isArray(intervals) && intervals.length && intervals.length <= 604 &&
      Array.isArray(events) && events.length <= 201 && knownAt === report.knownAt &&
      typeSha256 === selectedEvent.typeSha256 && page.typeSourceSha256 === selectedEvent.typeSourceSha256 &&
      ['sameEvent','recovery','causation'].every(k => page[k] === 'unknown'));
    const lines = ['두 실패 요청이 발생한 초를 포함합니다. 동일 사건 여부와 복구 여부, 장애 원인은 미확인입니다.'];
    const seen = new Set();
    for (const event of events) {
      const key = event.sourceSha256+':'+event.referenceSha256;
      requireFlow(!seen.has(key) && [event.sourceSha256,event.referenceSha256,event.typeSha256].every(digestValid) &&
        Number.isSafeInteger(event.classifiedAt) && event.classifiedAt >= 0 && event.classifiedAt <= knownAt);
      seen.add(key);
    }
    let cursor = selectedFailure.occurredAt, complete = true;
    const used = new Map();
    for (const row of intervals) {
      const {side,validFrom:start,validUntil:end,coverageSources:coverage,eventIndexes:indexes} = row;
      const before = start < retired.validUntil;
      requireFlow(start === cursor && Number.isSafeInteger(end) && start < end &&
        side === (before ? 'retired' : 'successor') && (!before || end <= retired.validUntil) &&
        Array.isArray(coverage) && coverage.length <= 100 && coverage.every(digestValid) &&
        new Set(coverage).size === coverage.length && Array.isArray(indexes) &&
        indexes.every(i => Number.isInteger(i) && i >= 0 && i < events.length) &&
        new Set(indexes).size === indexes.length);
      const active = indexes.map(i => {
        const prior = used.get(i);
        requireFlow(!prior || (prior.side === side && prior.end === start));
        used.set(i,{side,end});
        return events[i];
      });
      const matches = (a,b) => ['sourceSha256','referenceSha256','typeSha256','classifiedAt'].every(k => a[k] === b[k]);
      const known = before ? [selectedEvent] : successorEvents;
      for (const event of known) {
        const overlap = event.validFrom < end && start < event.validUntil;
        requireFlow(active.some(a => matches(a,event)) === overlap &&
          (!overlap || (event.validFrom <= start && end <= event.validUntil)));
      }
      requireFlow(active.every(a => before ? !successorEvents.some(e => matches(a,e)) : known.some(e => matches(a,e))));
      const observed = active.some(a => a.typeSha256 === typeSha256);
      requireFlow(row.status === (observed ? 'observed' : coverage.length ? 'unobserved' : 'gap'));
      if (!coverage.length) complete = false;
      const label = observed ? '동종 사건 관측' : coverage.length ? '동종 사건 미관측' : '수집 공백 · 관측 여부 미확인';
      lines.push((before ? '교체 전 ' : '교체 후 ')+start+'초 이상 '+end+'초 미만 · '+label,
        coverage.length ? '수집 출처 '+coverage.join(' · ') : '수집 범위 미확인');
      for (const e of active) lines.push((e.typeSha256 === typeSha256 ? '동종 사건 ' : '다른 유형의 사건 ')+
        e.referenceSha256+' · 출처 '+e.sourceSha256);
      cursor = end;
    }
    requireFlow(cursor === firstRequest.occurredAt+1 && used.size === events.length &&
      status === (complete ? 'complete' : 'partial'));
    return {lines};
  }

  function consumerSuccessor(page,services,seen) {
    const r = page.successorPage;
    requireFlow(r.origin === 'synthetic');
    const limit = ' 기존 배포의 복구와 인과관계는 미확인입니다.';
    if (r.status === 'restricted') return '교체 후 요청 조회 권한이 제한되었습니다.'+limit;
    const notices = {successor_gap:'교체 기록에 공백이 있습니다.',late_successor:'조사 시점 이후에 확인된 교체 기록입니다.',
      ambiguous_successor:'후속 배포 후보가 여러 개입니다.',unverified_replacement:'교체 근거가 일치하지 않습니다.',
      successor_scope_mismatch:'교체 범위가 일치하지 않습니다.',conflicting_successor_request:'후속 요청 기록이 상충합니다.'};
    if (!['complete','empty'].includes(r.status)) {
      requireFlow(Object.hasOwn(notices,r.reason));
      return notices[r.reason]+limit;
    }
    const {retired:old,successor:next,selectedFailure:f,knownAt,firstRequest:q} = r;
    const index = page.consumers.findIndex(row => row.requests.some(item => canonical(item) === canonical(f)));
    const row = page.consumers[index];
    requireFlow(row && row.serviceSha256 === r.serviceSha256 && f.outcome === 'failure' &&
      canonical(page.selectedEvent) === canonical(r.selectedEvent) && r.recovery === 'unknown' && r.causation === 'unknown' &&
      ['deploymentSha256','buildIdentitySha256','workloadSha256'].every(k => old[k] === row[k]) &&
      old.assetSha256 === page.assetSha256 && old.generationSha256 === page.generationSha256 &&
      row.mappings.some(m => m.validFrom <= f.occurredAt && f.occurredAt < m.validUntil &&
        m.linkSourceSha256 === old.linkSourceSha256 && m.assetSourceSha256 === old.assetSourceSha256) &&
      old.deploymentSha256 !== next.deploymentSha256 && old.validUntil === next.validFrom &&
      [knownAt,next.validFrom].every(Number.isSafeInteger) && knownAt >= page.knownAt &&
      r.selectedEvent.validUntil <= next.validFrom && next.validFrom <= knownAt && (q === null) === (r.status === 'empty'));
    const lines = ['별도 합성 사례 · 교체 '+next.validFrom+'초 · 조사 시점 '+knownAt+'초',
      '기존 실패 요청 '+f.referenceSha256+' · 작업 '+f.operationSha256];
    for (const [label,item] of [['교체 전',old],['교체 후',next]]) {
      requireFlow(['deployment','buildIdentity','workload','asset','generation','assetSource','linkSource']
        .every(k => digestValid(item[k+'Sha256'])) && [item.assetKnownAt,item.linkKnownAt]
        .every(t => Number.isSafeInteger(t) && t >= 0 && t <= knownAt));
      lines.push(label+' 배포 '+item.deploymentSha256+' · 빌드 '+item.buildIdentitySha256,
        '자산 '+item.assetSha256+' · 세대 '+item.generationSha256,
        '연결 출처 '+item.linkSourceSha256+' · 자산 출처 '+item.assetSourceSha256);
    }
    if (!q) return '교체 후 같은 작업의 요청이 관측되지 않았습니다.'+limit;
    requireFlow(['success','failure'].includes(q.outcome) && digestValid(q.sourceSha256) && digestValid(q.referenceSha256) &&
      !seen.has(q.sourceSha256+':'+q.referenceSha256) && [q.occurredAt,q.collectedAt].every(Number.isSafeInteger) &&
      next.validFrom <= q.occurredAt && q.occurredAt <= q.collectedAt && q.collectedAt <= knownAt);
    lines.push('첫 요청 '+q.occurredAt+'초 · '+(q.outcome === 'success' ? '성공' : '실패')+' · 수집 '+q.collectedAt+
      '초 · 요청 '+q.referenceSha256+' · 출처 '+q.sourceSha256,limit.trim());
    if (page.ownerPage) {
      const owner = page.handoffPage ? handoffDetails(r,page.ownerPage,page.teamPage,page.handoffPage,page.ownerChangePage) :
        page.teamPage ? successorTeamDetails(r,page.ownerPage,page.teamPage) :
        successorOwnerDetails(r,page.ownerPage);
      services[index].compareOwners = !!page.ownerChangePage;
      services[index].compareHandoff = !!page.handoffPage;
      services[index].compareTeams = !!page.teamPage;
      if (owner.notice) lines.push(owner.notice);
      else {
        services[index].ownerLines = owner.lines;
        if (page.recurrencePage !== undefined) {
          const comparison = recurrenceDetails(r,page.recurrencePage);
          if (comparison.notice) lines.push(comparison.notice);
          else {
            services[index].eventLines = comparison.lines;
            if (page.intervalPage !== undefined) {
              const result = intervalDetails(page.recurrencePage,page.intervalPage);
              if (result.notice) lines.push(result.notice);
              else {
                services[index].intervalLines = result.lines;
                if (page.requestOutcomes !== undefined) {
                  const view = intervalRequests(page.recurrencePage,page.intervalPage,page.requestOutcomes);
                  if (view.notice) result.lines.push(view.notice);
                  else {
                    if (page.retryLinks) {
                      const notice = retryDetails(page.requestOutcomes,page.retryLinks,view.groups,page.executionPaths,page.versions,page.componentCalls,page.targets,page.targetOwners,page.targetTeams,page.transfers);
                      if (notice) result.lines.push(notice);
                    }
                    services[index].requestGroups = view.groups;
                  }
                }
              }
            }
          }
        }
      }
    }
    services[index].successor = lines;
  }

  function consumerRecovery(page,services,seen) {
    const r = page.recoveryPage;
    requireFlow(r.origin === 'synthetic');
    const limit = ' 전체 복구와 인과관계는 미확인입니다.';
    if (r.status === 'restricted') return '후속 요청 조회 권한이 제한되었습니다.'+limit;
    const notices = {event_not_ended:'조사 시점에 사건이 끝나지 않았습니다.',changed_binding:'배포 또는 자산 연결이 바뀌었습니다.',
      followup_gap:'후속 수집에 공백이 있습니다.',late_followup:'조사 시점 이후에 수집된 요청입니다.',
      conflicting_followup:'후속 요청 기록이 상충합니다.',unverified_consumer_failure:'실패 요청의 근거가 일치하지 않습니다.'};
    if (!['complete','empty'].includes(r.status)) {
      requireFlow(Object.hasOwn(notices,r.reason));
      return notices[r.reason]+limit;
    }
    const {selectedFailure:f,firstSuccess:first,subsequentFailure:again,knownAt,observedCount:n} = r;
    const index = page.consumers.findIndex(row => row.requests.some(q => canonical(q) === canonical(f)));
    const row = page.consumers[index];
    requireFlow(row && f.outcome === 'failure' && canonical(page.selectedEvent) === canonical(r.selectedEvent) &&
      r.assetSha256 === page.assetSha256 && r.generationSha256 === page.generationSha256 &&
      ['serviceSha256','deploymentSha256','buildIdentitySha256','workloadSha256'].every(k => row[k] === r.binding[k]) &&
      row.mappings.some(m => m.validFrom <= f.occurredAt && f.occurredAt < m.validUntil &&
        m.assetSourceSha256 === r.assetSourceSha256 && m.linkSourceSha256 === r.linkSourceSha256) &&
      r.recovery === 'unknown' && r.causation === 'unknown' && Number.isSafeInteger(knownAt) &&
      knownAt >= Math.max(page.knownAt,r.selectedEvent.validUntil) && countValid(n) && n <= 100 &&
      (r.status === 'empty') === (n === 0) && n >= Number(first !== null)+Number(again !== null));
    if (!n) return '사건 종료 후 같은 작업의 요청이 관측되지 않았습니다.'+limit;
    const lines = ['실패 요청 '+f.referenceSha256+' · 작업 '+f.operationSha256,
      '사건 종료 '+r.selectedEvent.validUntil+'초 · 조사 시점 '+knownAt+'초 · 후속 요청 '+n+'건'];
    for (const [item,outcome,label] of [[first,'success','첫 성공'],[again,'failure','재실패']]) {
      if (item === null) continue;
      const pin = item.sourceSha256+':'+item.referenceSha256;
      requireFlow(item.outcome === outcome && digestValid(item.sourceSha256) && digestValid(item.referenceSha256) &&
        !seen.has(pin) && [item.occurredAt,item.collectedAt].every(Number.isSafeInteger) &&
        r.selectedEvent.validUntil <= item.occurredAt && item.occurredAt <= item.collectedAt && item.collectedAt <= knownAt &&
        (outcome === 'success' || (first && first.occurredAt < item.occurredAt)));
      seen.add(pin);
      lines.push(label+' '+item.occurredAt+'초 · 수집 '+item.collectedAt+'초 · 요청 '+item.referenceSha256+' · 출처 '+item.sourceSha256);
    }
    if (!first) lines.push('성공 요청 미관측');
    else if (!again) lines.push('첫 성공 이후 재실패 미관측');
    const last = again || first;
    lines.push((last && (last.occurredAt === knownAt || n === (again ? 2 : 1)) ?
      '마지막 관측 '+last.occurredAt+'초.' : '마지막 관측 시각은 미확인입니다.')+limit);
    services[index].recovery = lines;
  }

  function eventConsumers(page,events,cards) {
    requireFlow(page.origin === 'synthetic');
    const notices = {consumer_history_gap:'서비스 수집에 공백이 있습니다.',
      late_consumer_mapping:'조사 시점 이후에 확인된 자산 연결입니다.',
      late_consumer_request:'조사 시점 이후에 수집된 서비스 요청입니다.',
      conflicting_consumer_history:'서비스별 관측 기록이 상충합니다.',
      unverified_span_event:'선택한 사건의 근거가 일치하지 않습니다.'};
    if (page.status === 'restricted') return '서비스 조회 권한이 제한되었습니다.';
    if (!['complete','empty'].includes(page.status)) {
      requireFlow(Object.hasOwn(notices,page.reason));
      return notices[page.reason];
    }
    const {selectedEvent:event,knownAt,consumers} = page;
    const match = cards.get(event.sourceSha256+':'+event.referenceSha256);
    requireFlow(match && canonical(event) === canonical(match.event) && knownAt === events.knownAt &&
      page.assetSha256 === match.row.assetSha256 && page.generationSha256 === match.row.generationSha256 &&
      page.propagation === 'unknown' && Array.isArray(consumers) && consumers.length <= 100 &&
      (page.status === 'empty') === !consumers.length);
    const seen = new Set(), builds = new Map(), rows = new Set();
    let mappings = 0;
    match.card.services = consumers.map((row,i) => {
      const {serviceSha256,buildIdentitySha256,deploymentSha256,workloadSha256,requests} = row;
      const key = serviceSha256+':'+deploymentSha256;
      const identity = key+':'+workloadSha256;
      requireFlow([serviceSha256,buildIdentitySha256,deploymentSha256,workloadSha256].every(digestValid) &&
        serviceSha256 !== events.serviceSha256 && !rows.has(identity) &&
        (!builds.has(key) || builds.get(key) === buildIdentitySha256) &&
        Array.isArray(row.mappings) && row.mappings.length && (mappings += row.mappings.length) <= 100 &&
        Array.isArray(requests) && requests.length <= 100);
      rows.add(identity);
      builds.set(key,buildIdentitySha256);
      const lines = ['서비스 '+serviceSha256,'배포 '+deploymentSha256,'빌드 '+buildIdentitySha256,
        '워크로드 '+workloadSha256,'자산 '+page.assetSha256,'세대 '+page.generationSha256];
      for (const m of row.mappings) {
        requireFlow([m.validFrom,m.validUntil,m.linkKnownAt,m.assetKnownAt].every(Number.isSafeInteger) &&
          event.validFrom <= m.validFrom && m.validFrom < m.validUntil && m.validUntil <= event.validUntil &&
          m.validFrom <= knownAt && [m.linkKnownAt,m.assetKnownAt].every(t => t >= 0 && t <= knownAt) &&
          digestValid(m.linkSourceSha256) && digestValid(m.assetSourceSha256));
        lines.push(m.validFrom+'초 이상 '+m.validUntil+'초 미만 · 연결 출처 '+m.linkSourceSha256+' · 자산 출처 '+m.assetSourceSha256);
      }
      for (const r of requests) {
        const pin = r.sourceSha256+':'+r.referenceSha256;
        requireFlow([r.sourceSha256,r.referenceSha256,r.operationSha256].every(digestValid) &&
          !seen.has(pin) && seen.size < 100 && ['failure','success'].includes(r.outcome) &&
          [r.occurredAt,r.collectedAt].every(Number.isSafeInteger) && r.occurredAt <= r.collectedAt &&
          r.collectedAt <= knownAt && row.mappings.some(m => m.validFrom <= r.occurredAt && r.occurredAt < m.validUntil));
        seen.add(pin);
        lines.push(r.occurredAt+'초 '+(r.outcome === 'failure' ? '실패' : '성공')+' 요청 '+r.referenceSha256+
          ' · 출처 '+r.sourceSha256+' · 작업 '+r.operationSha256);
      }
      requireFlow(row.failureObserved === requests.some(r => r.outcome === 'failure'));
      const label = row.failureObserved ? '실패 요청 관측' : requests.length ? '성공 요청만 관측' : '요청 미관측';
      return {title:'서비스 '+(i+1)+' · '+label,lines};
    });
    if (page.successorPage) {
      const notice = consumerSuccessor(page,match.card.services,seen);
      if (notice) match.card.lines.push(notice);
    } else if (page.recoveryPage) {
      const notice = consumerRecovery(page,match.card.services,seen);
      if (notice) match.card.lines.push(notice);
    }
    match.card.lines.push(consumers.length ? '같은 자산을 사용한 다른 서비스의 배포별 관측입니다. 장애 전파는 미확인입니다.' :
      '같은 세대의 자산을 함께 사용한 다른 서비스가 확인되지 않았습니다.');
  }

  function siblingEventDetails(spans,page,consumers) {
    const cardsByPin = new Map();
    requireFlow(page.origin === 'synthetic');
    if (page.status === 'restricted') return '사건 조회 권한이 제한되었습니다.';
    const notices = {sibling_event_gap:'사건 수집에 공백이 있습니다.',
      late_sibling_event:'조사 시점 이후에 수집된 사건입니다.',
      unmatched_event_binding:'사건의 자산 세대 또는 배포가 일치하지 않습니다.',
      conflicting_sibling_event:'같은 출처와 참조의 사건 기록이 상충합니다.',
      sibling_event_limit:'사건과 호출의 연결이 표시 한도를 넘었습니다.',
      missing_sibling_spans:'대조할 호출이 없습니다.',unverified_sibling_spans:'호출 근거가 일치하지 않습니다.'};
    if (!['complete','empty'].includes(page.status)) {
      requireFlow(Object.hasOwn(notices,page.reason));
      return notices[page.reason];
    }
    const {relation,...base} = page;
    requireFlow(relation === 'time_overlap' && spans.status === 'complete');
    const projection = {...base,status:spans.status,deployments:page.deployments.map(row => ({
      ...row,references:row.references.map(ref => ({...ref,spans:ref.spans.map(({events,...call}) => call)}))
    }))};
    requireFlow(canonical(projection) === canonical(spans));
    const records = new Map(), result = new Map();
    const ns = t => BigInt(t)*1000000000n;
    let links = 0;
    for (const row of page.deployments) {
      const groups = new Map(), calls = [];
      for (const ref of row.references) for (const call of ref.spans) {
        const pins = new Set();
        calls.push({call,pins});
        requireFlow(Array.isArray(call.events) && (links += call.events.length) <= 100);
        for (const event of call.events) {
          const {sourceSha256,referenceSha256,validFrom,validUntil,knownAt} = event;
          const pin = sourceSha256+':'+referenceSha256;
          const identity = canonical([row.deploymentSha256,row.buildIdentitySha256,row.workloadSha256,
            row.assetSha256,row.generationSha256,event]);
          requireFlow(digestValid(sourceSha256) && digestValid(referenceSha256) && !pins.has(pin) &&
            [validFrom,validUntil,knownAt].every(Number.isSafeInteger) && 0 <= validFrom &&
            validFrom < validUntil && validFrom <= knownAt && knownAt <= page.knownAt &&
            (!records.has(pin) || records.get(pin) === identity));
          pins.add(pin);
          records.set(pin,identity);
          if (!groups.has(pin)) groups.set(pin,{event,lines:[],count:0});
          const group = groups.get(pin);
          group.count++;
          group.lines.push(ref.occurredAt+'초 '+(ref.outcome === 'success' ? '성공' : '실패')+
            ' 요청 · '+(call.error ? '호출 오류 기록 있음' : '호출 오류 기록 없음'),
            '요청 '+ref.referenceSha256+' · 출처 '+ref.sourceSha256,
            '호출 '+call.referenceSha256+' · 출처 '+call.sourceSha256,
            call.startUnixNano+'–'+call.endUnixNano+' (유닉스 나노초)');
        }
      }
      const cards = [groups.size ? '운영 사건 '+groups.size+'건 · 시간이 겹쳐도 장애 원인은 미확인입니다.' :
        calls.length ? '호출과 시간이 겹친 운영 사건이 없습니다.' : '대조할 호출이 없습니다.'];
      for (const [pin,{event,lines,count}] of groups) {
        const {validFrom,validUntil,knownAt} = event;
        for (const {call,pins} of calls)
          requireFlow(pins.has(pin) === (ns(validFrom) <= BigInt(call.endUnixNano) && BigInt(call.startUnixNano) < ns(validUntil)));
        cards.push({title:'사건 '+cards.length+' · '+validFrom+'초 이상 '+validUntil+'초 미만 · 연결 호출 '+count+'건',
          lines:['사건 '+event.referenceSha256+' · 출처 '+event.sourceSha256,'수집 '+knownAt+'초 (유닉스 초)',...lines]});
        cardsByPin.set(pin,{event,row,card:cards.at(-1)});
      }
      result.set(siblingKey(row.side,row),cards);
    }
    requireFlow((page.status === 'empty') === (links === 0));
    if (consumers) {
      const notice = eventConsumers(consumers,page,cardsByPin);
      if (notice) for (const cards of result.values()) cards.unshift(notice);
    }
    return result;
  }

  function siblingRequestDetails(cut,peers,page,spans,events,consumers) {
    requireFlow(page.origin === 'synthetic');
    const candidates = Object.entries(peers.sides).flatMap(([side,group]) =>
      group.candidates.map(candidate => ({side,candidate,call:group.observedCall})));
    const notices = {sibling_request_gap:'요청 수집에 공백이 있습니다.',
      late_sibling_request:'조사 시점 이후에 수집된 요청입니다.',
      unmatched_sibling_binding:'자산 세대 또는 연결이 일치하지 않습니다.',
      ambiguous_sibling_window:'배포의 유효 구간이 상충합니다.',
      conflicting_sibling_request:'요청 기록이 상충합니다.',
      unverified_sibling_deployments:'점검 후보가 일치하지 않습니다.'};
    if (!['complete','empty'].includes(page.status)) {
      const restricted = page.status === 'restricted';
      requireFlow(restricted || Object.hasOwn(notices,page.reason));
      const message = restricted ? '요청 조회 권한이 제한되었습니다.' : notices[page.reason];
      return new Map(candidates.map(({side,candidate}) => [siblingKey(side,candidate),[message]]));
    }
    const {knownAt,deployments,operationSha256} = page;
    requireFlow(page.serviceSha256 === cut.serviceSha256 && knownAt === cut.knownAt &&
      operationSha256 === cut.selectedPeerFailure.operationSha256 && digestValid(operationSha256) &&
      page.execution === 'unknown' && page.causation === 'unknown' &&
      Array.isArray(deployments) && deployments.length === candidates.length);
    const comparisons = spans && siblingSpanDetails(page,spans);
    const incidents = events && comparisons instanceof Map && siblingEventDetails(spans,events,consumers);
    const seen = new Map();
    const details = new Map();
    for (const {side,candidate,call} of candidates) {
      const matches = deployments.filter(d => d.side === side && d.deploymentSha256 === candidate.deploymentSha256);
      requireFlow(matches.length === 1);
      const {failureAt:at,startInclusive:start,endExclusive:end,references} = matches[0];
      requireFlow(['workload','asset','generation'].every(k => matches[0][k+'Sha256'] === candidate[k+'Sha256']) &&
        matches[0].buildIdentitySha256 === call.buildIdentitySha256 && at === call.occurredAt &&
        [start,at,end].every(Number.isSafeInteger) && start >= 0 && start <= at && at < end && end <= knownAt+1 &&
        Array.isArray(references) && references.length <= 100);
      const periods = {before:[],at:[],after:[]}, local = new Set();
      for (const r of references) {
        const {sourceSha256,referenceSha256,occurredAt:t,collectedAt,outcome,period} = r;
        const key = sourceSha256+':'+referenceSha256;
        const identity = [candidate.deploymentSha256,candidate.generationSha256,t,collectedAt,outcome].join(':');
        requireFlow(digestValid(sourceSha256) && digestValid(referenceSha256) && !local.has(key) &&
          (!seen.has(key) || seen.get(key) === identity) && ['success','failure'].includes(outcome) &&
          Number.isSafeInteger(t) && Number.isSafeInteger(collectedAt) && start <= t && t < end &&
          t <= collectedAt && collectedAt <= knownAt && period === (t < at ? 'before' : t === at ? 'at' : 'after'));
        local.add(key);
        seen.set(key,identity);
        periods[period].push('발생 '+t+' · '+(outcome === 'success' ? '성공' : '실패')+' · 수집 '+collectedAt+
          ' · 요청 '+referenceSha256+' · 출처 '+sourceSha256);
      }
      const lines = ['실패 시각 '+at+' · 조사 시점 '+knownAt+' · 관측 구간 '+start+' 이상 '+end+' 미만(유닉스 초)'];
      for (const [key,label,outside] of [['before','실패 직전',start === at],['at','실패와 동시',false],['after','실패 이후',end === at+1]])
        lines.push(label+' · '+(outside ? '관측 범위 밖으로 미확인' : periods[key].length+'건'),...periods[key]);
      lines.push('작업 '+operationSha256+' · 구성요소 실행과 장애 원인은 미확인입니다.');
      if (typeof comparisons === 'string') lines.unshift(comparisons);
      else if (comparisons) lines.unshift('호출 구간 비교 · 오류 기록만으로 장애 원인을 알 수 없습니다.',
        ...comparisons.get(siblingKey(side,candidate)));
      if (incidents) lines.unshift(...(typeof incidents === 'string' ? [incidents] : incidents.get(siblingKey(side,candidate))));
      details.set(siblingKey(side,candidate),lines);
    }
    requireFlow(seen.size <= 100 && (page.status === 'empty') === (seen.size === 0));
    return details;
  }

  function siblingLines(cut,page,requests,spans,events,consumers) {
    requireFlow(page.origin === 'synthetic');
    if (page.status === 'restricted') return ['다른 배포의 조회 권한이 제한되었습니다.'];
    const notices = {sibling_mapping_gap:'수집 공백으로 점검 후보를 확인할 수 없습니다.',
      late_sibling_mapping:'조사 시점 이후에 수집한 배포 기록입니다.',
      ambiguous_sibling_mapping:'배포와 자산 기록이 상충합니다.',
      unverified_cut_contacts:'담당 근거가 일치하지 않습니다.'};
    if (!['complete','empty'].includes(page.status)) {
      requireFlow(Object.hasOwn(notices,page.reason));
      return [notices[page.reason]];
    }
    for (const key of ['knownAt','selectedCut','selectedVersionSha256','serviceSha256'])
      requireFlow(canonical(page[key]) === canonical(cut[key]));
    const sides = ['before','after'].filter(s => cut[s].versions.some(v =>
      v.status === 'required' && v.reachedVersionSha256 === cut.selectedVersionSha256));
    requireFlow(sides.length && canonical(Object.keys(page.sides).sort()) === canonical([...sides].sort()) &&
      page.execution === 'unknown' && page.causation === 'unknown');
    const requestDetails = requests && siblingRequestDetails(cut,page,requests,spans,events,consumers);
    const lines = [];
    let count = 0;
    for (const side of sides) {
      const {observedCall:call,candidates} = page.sides[side];
      requireFlow(canonical(call) === canonical(cut[side].call) && Array.isArray(candidates) && candidates.length <= 100);
      count += candidates.length;
      lines.push((side === 'before' ? '첫 실패' : '재실패')+' · 점검 후보 '+candidates.length+'건',
        '실패가 관측된 배포 '+call.deploymentSha256+' · 자산 '+call.assetSha256+' · 세대 '+call.generationSha256);
      const deployments = new Set([call.deploymentSha256]), workloads = new Set([call.workloadSha256]);
      const generations = new Map([[call.assetSha256,call.generationSha256]]);
      for (const c of candidates) {
        requireFlow(['deployment','workload','asset','generation','linkSource','assetSource'].every(k => digestValid(c[k+'Sha256'])) &&
          c.status === 'inspection_candidate' && c.request === 'unknown' &&
          c.sharedWithObserved === (c.assetSha256 === call.assetSha256) &&
          !deployments.has(c.deploymentSha256) && !workloads.has(c.workloadSha256) &&
          (!generations.has(c.assetSha256) || generations.get(c.assetSha256) === c.generationSha256));
        deployments.add(c.deploymentSha256);
        workloads.add(c.workloadSha256);
        generations.set(c.assetSha256,c.generationSha256);
        lines.push((c.sharedWithObserved ? '같은 자산 세대 공유' : '별도 자산')+(requests ? ' · 장애 전파 미확인' : ' · 후보 배포의 요청과 장애 전파는 미확인입니다.'),
          '후보 배포 '+c.deploymentSha256+' · 워크로드 '+c.workloadSha256+' · 연결 출처 '+c.linkSourceSha256,
          '자산 '+c.assetSha256+' · 세대 '+c.generationSha256+' · 자산 출처 '+c.assetSourceSha256);
        if (requestDetails) lines.push({number:deployments.size-1,side,lines:requestDetails.get(siblingKey(side,c))});
      }
    }
    requireFlow((page.status === 'empty') === (count === 0));
    return lines;
  }

  function appendCutAssets(item,cut,contacts,siblings) {
    const panel = node('details');
    const heading = node('summary',null,'합류 예제 · 공통 연결에서 두 빌드의 배포와 자산 보기');
    panel.append(heading,button('공통 연결 비교로 돌아가기',() => {
      panel.open = false;
      heading.focus();
      heading.scrollIntoView({block:'center'});
    }),muted('원래 경로와 구분한 합성 예제입니다. 실제 실행과 장애 원인은 미확인입니다.'),
      node('p',null,(cut.selectedSide === 'before' ? '첫 실패' : '재실패')+' 목표 버전 '+cut.selectedVersionSha256));
    for (const [label,n] of [['출발',cut.selectedCut.parent],['도착',cut.selectedCut.child]])
      panel.append(node('p',null,label+' · 이름 공간 '+n.namespaceSha256+' · 구성요소 '+n.nameSha256+' · 버전 '+n.versionSha256));
    if (contacts) {
      const detail = node('details');
      const title = node('summary',null,'필수 통과 빌드의 담당 팀과 자산 소유자 보기');
      detail.append(title,button('배포와 자산 비교로 돌아가기',() => {
        detail.open = false;
        title.focus();
        title.scrollIntoView({block:'center'});
      }),...contacts.map(line => node('p',null,line)));
      if (siblings) {
        const peers = node('details');
        const summary = node('summary',null,'같은 빌드의 다른 배포와 공유 자산 보기');
        peers.append(summary,button('담당 근거로 돌아가기',() => {
          peers.open = false;
          summary.focus();
          summary.scrollIntoView({block:'center'});
        }),...siblings.map(entry => {
          if (typeof entry === 'string') return node('p',null,entry);
          const requests = node('details');
          const heading = node('summary',null,(entry.side === 'before' ? '첫 실패' : '재실패')+' 후보 '+entry.number+'의 동일 작업 요청 보기');
          requests.append(heading,button('점검 후보로 돌아가기',() => {
            requests.open = false;
            heading.focus();
            heading.scrollIntoView({block:'center'});
          }));
          const grid = node('div');
          grid.style.cssText = 'display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,18rem),1fr));gap:0.75rem';
          for (const line of entry.lines) {
            if (typeof line === 'string') {
              requests.append(node('p',null,line));
              continue;
            }
            if (!grid.parentNode) requests.append(grid);
            const card = node('details'), label = node('summary',null,line.title);
            card.append(label,...line.lines.map(text => node('p',null,text)),button('호출 비교로 돌아가기',() => {
              card.open = false;
              label.focus();
              label.scrollIntoView({block:'center'});
            }));
            for (const service of line.services || []) {
              const detail = node('details');
              detail.append(node('summary',null,service.title),...service.lines.map(text => node('p',null,text)),
                button('사건으로 돌아가기',() => {
                  detail.open = false;
                  label.focus();
                  label.scrollIntoView({block:'center'});
                }));
              if (service.recovery || service.successor) {
                const follow = node('details');
                follow.append(node('summary',null,service.successor ? '교체 전후 배포와 첫 요청' : '사건 종료 후 같은 배포의 요청'),
                  ...(service.successor || service.recovery).map(text => node('p',null,text)),button('서비스로 돌아가기',() => {
                    follow.open = false;
                    detail.firstElementChild.focus();
                    detail.firstElementChild.scrollIntoView({block:'center'});
                  }));
                for (const [rows,title] of [
                  [service.intervalLines,'두 실패 사이의 동종 사건과 수집 구간'],
                  [service.eventLines,'교체 전후 사건 유형과 분류 출처'],
                  [service.ownerLines,service.compareOwners ? '교체 전후 담당 팀과 자산 소유자 비교' :
                    service.compareHandoff ? '교체 전후 실패 요청의 담당 팀 비교' :
                    service.compareTeams ? '첫 실패 요청의 담당 팀과 자산 소유자 비교' : '첫 실패 요청의 자산 소유자 기록']
                ]) {
                  if (!rows) continue;
                  const comparison = node('details');
                  comparison.append(node('summary',null,title),
                    ...rows.map(text => node('p',null,text)),button('첫 요청으로 돌아가기',() => {
                      comparison.open = false;
                      follow.firstElementChild.focus();
                      follow.firstElementChild.scrollIntoView({block:'center'});
                    }));
                  if (rows === service.intervalLines && service.requestGroups) {
                    const list = node('details');
                    list.append(node('summary',null,'구간별 요청 결과와 출처'),
                      node('p',null,'성공 요청만으로 서비스 복구를 판단할 수 없습니다. 장애 원인도 미확인입니다.'));
                    for (const group of service.requestGroups) {
                      const entry = node('details');
                      const summary = node('summary',null,group.title);
                      entry.append(summary,...group.lines.map(text => node('p',null,text)),
                        button('선택한 구간으로 돌아가기',() => {
                          entry.open = false;
                          summary.focus();
                          summary.scrollIntoView({block:'center'});
                        }));
                      for (const link of group.links || []) {
                        const detail = node('details');
                        detail.append(node('summary',null,link.title),...link.lines.map(text => node('p',null,text)),
                          button('원래 구간으로 돌아가기',() => {
                            detail.open = false;
                            summary.focus();
                            summary.scrollIntoView({block:'center'});
                          }));
                        if (link.packages) {
                          const inventory = node('details');
                          inventory.append(node('summary',null,'패키지 버전과 목록 출처'),
                            ...link.packages.map(text=>node('p',null,text)),
                            button('선행 실패로 돌아가기',()=>{
                              inventory.open = false;
                              detail.firstElementChild.focus();
                              detail.firstElementChild.scrollIntoView({block:'center'});
                            }));
                          if (link.calls?.notice) inventory.lastElementChild.before(node('p',null,link.calls.notice));
                          if (link.calls?.lines) {
                            const calls = node('details');
                            calls.append(node('summary',null,'요청별 패키지 호출 근거'),
                              node('p',null,'합성 자료입니다. 호출이 관측되지 않아도 실행하지 않았다고 단정할 수 없습니다.'),
                              ...link.calls.lines.map(text=>node('p',null,text)),
                              button('패키지 비교로 돌아가기',()=>{
                                calls.open = false;
                                inventory.firstElementChild.focus();
                                inventory.firstElementChild.scrollIntoView({block:'center'});
                              }));
                            const targets = link.calls.targets;
                            if (targets?.notice) calls.lastElementChild.before(node('p',null,targets.notice));
                            if (targets?.lines) {
                              const comparison = node('details');
                              comparison.append(node('summary',null,'호출별 접근 대상 비교'),
                                ...targets.lines.map(text=>node('p',null,text)),
                                button('호출 근거로 돌아가기',()=>{
                                  comparison.open = false;
                                  calls.firstElementChild.focus();
                                  calls.firstElementChild.scrollIntoView({block:'center'});
                                }));
                              const owners = targets.owners;
                              if (owners?.notice) comparison.lastElementChild.before(node('p',null,owners.notice));
                              if (owners?.lines) {
                                const detail = node('details');
                                detail.append(node('summary',null,'접근 당시 자산 담당 비교'),
                                  ...owners.lines.map(text=>node('p',null,text)),
                                  button('대상 비교로 돌아가기',()=>{
                                    detail.open = false;
                                    comparison.firstElementChild.focus();
                                    comparison.firstElementChild.scrollIntoView({block:'center'});
                                  }));
                                if (owners.roles?.notice) detail.lastElementChild.before(node('p',null,owners.roles.notice));
                                if (owners.roles?.lines) {
                                  const roles = node('details');
                                  roles.append(node('summary',null,'배포와 자산 담당 팀 비교'),
                                    ...owners.roles.lines.map(text=>node('p',null,text)),
                                    button('자산 담당 비교로 돌아가기',()=>{
                                      roles.open = false;
                                      detail.firstElementChild.focus();
                                      detail.firstElementChild.scrollIntoView({block:'center'});
                                    }));
                                  const transfers = owners.roles.transfers;
                                  if (transfers?.notice) roles.lastElementChild.before(node('p',null,transfers.notice));
                                  if (transfers?.lines) {
                                    const handoff = node('details');
                                    handoff.append(node('summary',null,'조사 시점 업무 이관 내역'),
                                      ...transfers.lines.map(text=>node('p',null,text)),
                                      button('담당 팀 비교로 돌아가기',()=>{
                                        handoff.open = false;
                                        roles.firstElementChild.focus();
                                        roles.firstElementChild.scrollIntoView({block:'center'});
                                      }));
                                    roles.lastElementChild.before(handoff);
                                  }
                                  detail.lastElementChild.before(roles);
                                }
                                comparison.lastElementChild.before(detail);
                              }
                              calls.lastElementChild.before(comparison);
                            }
                            inventory.lastElementChild.before(calls);
                          }
                          detail.lastElementChild.before(inventory);
                        }
                        entry.lastElementChild.before(detail);
                      }
                      list.append(entry);
                    }
                    comparison.lastElementChild.before(list);
                  }
                  follow.lastElementChild.before(comparison);
                }
                detail.append(follow);
              }
              card.append(detail);
            }
            grid.append(card);
          }
          return requests;
        }));
        detail.append(peers);
      }
      panel.append(detail);
    }
    const labels = {required:'필수 통과',partial_bypass:'일부 우회',not_traversed:'미통과',not_observed:'미관측'};
    for (const side of ['before','after']) {
      const {call,versions,declarations} = cut[side];
      panel.append(node('strong',null,(side === 'before' ? '첫 실패' : '재실패')+' · 빌드 '+call.buildIdentitySha256));
      for (const v of versions) {
        panel.append(node('p',null,'목표 버전 '+v.reachedVersionSha256),
          node('strong',null,labels[v.status]+(v.status === 'not_observed' ? '' :
            ' · 통과 '+v.through+'개 · 우회 '+v.bypass+'개')));
      }
      for (const [label,key] of [['배포','deployment'],['호출 출처','callSource'],['자산','asset'],
        ['연결 출처','linkSource'],['자산 출처','assetSource']])
        panel.append(node('p',null,label+' '+call[key+'Sha256']));
      for (const ref of declarations) panel.append(node('p',null,'선언 출처 '+ref.sourceSha256));
    }
    item.append(panel);
  }

  function appendCommonEdges(item,versions,sides) {
    item.append(node('strong',null,'모든 직접 의존 항목의 선언 경로 비교'),
      muted('목표 버전별로 모든 경로가 지나는 연결을 찾습니다. 실제 실행과 장애 영향은 미확인입니다.'));
    for (const {version,builds} of versions) {
      const detail = node('details');
      const heading = node('summary',null,'목표 버전 '+version+' · 공통 연결');
      detail.append(heading,button('목표 버전 비교로 돌아가기',() => {
        detail.open = false;
        heading.focus();
        heading.scrollIntoView({block:'center'});
      }));
      builds.forEach(({status,pathCount,commonEdges},i) => {
        detail.append(node('strong',null,(i ? '재실패' : '첫 실패')+' 빌드'));
        if (status === 'not_observed') return detail.append(muted('이 버전의 경로는 관측되지 않았습니다.'));
        detail.append(node('p',null,'전체 선언 경로 '+pathCount+'개 · 공통 연결 '+commonEdges.length+'개'));
        if (!commonEdges.length) detail.append(muted(status === 'direct' ?
          '직접 선언이 있어 패키지 사이의 연결을 끊어도 경로가 남습니다.' :
          '어느 한 연결을 끊어도 다른 경로가 남습니다.'));
        for (const {parent,child} of commonEdges) {
          for (const [label,n] of [['출발',parent],['도착',child]])
            detail.append(node('p',null,label+' · 이름 공간 '+n.namespaceSha256+' · 구성요소 '+n.nameSha256+' · 버전 '+n.versionSha256));
        }
        detail.append(...sides[i].lines.map(line => node('p',null,line)));
      });
      item.append(detail);
    }
  }

  function appendBypasses(detail,builds,sides) {
    if (!builds) return detail.append(muted('이 연결은 우회 경로를 분석하지 않았습니다.'));
    detail.append(muted('모든 직접 의존 항목에서 이 연결을 제외한 선언 경로를 셉니다. 실제 실행 여부와 장애 영향은 미확인입니다.'));
    builds.forEach((versions,j) => {
      detail.append(node('strong',null,(j ? '재실패' : '첫 실패')+' 빌드 · 전체 직접 의존 항목'));
      if (!versions.length) detail.append(muted('도달한 버전이 관측되지 않았습니다.'));
      for (const row of versions) {
        detail.append(node('p',null,'도달 버전 '+row.reachedVersionSha256),
          node('strong',null,'통과 '+row.through+'개 · 우회 '+row.bypass+'개'));
        row.routes.forEach((route,i) => {
          const path = node('details');
          path.append(node('summary',null,'우회 경로 '+(i+1)+' · '+route.title),
            ...sides[j].lines.concat(route.steps).map(line => node('p',null,line)));
          detail.append(path);
        });
      }
    });
  }

  function appendDependencyEdges(item,{root,rows,sides}) {
    item.append(node('strong',null,'직접 의존 항목 '+root+'의 패키지 연결 '+rows.length+'건'),
      muted(rows.length ? '화살표는 선언 방향입니다. 한쪽에서만 관측된 연결도 추가나 삭제로 단정할 수 없습니다.' :
        '직접 선언 경로에는 패키지 사이의 연결이 없습니다.'));
    const brief = n => n.nameSha256.slice(0,8)+'@'+n.versionSha256.slice(0,8);
    rows.forEach(({parent,child,before,after,bypasses},i) => {
      const detail = node('details');
      const heading = node('summary',null,'패키지 연결 '+(i+1)+' · '+brief(parent)+' → '+brief(child)+
        ' · 첫 실패 '+before.length+'개 / 재실패 '+after.length+'개'+
        (bypasses ? ' · 우회 경로 분석' : ''));
      detail.append(heading,button('패키지 연결 비교로 돌아가기',() => {
        detail.open = false;
        heading.focus();
        heading.scrollIntoView({block:'center'});
      }));
      if (bypasses !== undefined) appendBypasses(detail,bypasses,sides);
      for (const [label,n] of [['출발',parent],['도착',child]])
        detail.append(node('p',null,label+' · 이름 공간 '+n.namespaceSha256+' · 구성요소 '+n.nameSha256+' · 버전 '+n.versionSha256));
      [before,after].forEach((routes,j) => {
        detail.append(node('strong',null,(j ? '재실패' : '첫 실패')+' 빌드 · 통과 경로 '+routes.length+'개'));
        if (!routes.length) return detail.append(muted('이 연결을 지나는 경로는 관측되지 않았습니다.'));
        detail.append(...sides[j].lines.map(line => node('p',null,line)));
        routes.forEach((route,k) => detail.append(node('strong',null,'경로 '+(k+1)+' · '+route.title),
          ...route.steps.map(step => node('p',null,step))));
      });
      item.append(detail);
    });
  }

  function appendDependencyRoots(item, roots) {
    item.append(muted('직접 의존 항목별로 시작 버전과 도달 버전을 비교합니다. 한쪽에서만 관측해도 추가나 삭제를 뜻하지 않습니다.'));
    for (const root of roots) {
      const section = node('details');
      const heading = node('summary',null,root.title);
      section.append(heading,...root.lines.map(line => node('p',null,line)));
      for (const build of root.builds) {
        section.append(node('strong',null,build.title));
        if (!build.pairs.length) section.append(muted('이 항목의 경로는 관측되지 않았습니다.'));
        for (const pair of build.pairs) {
          const detail = node('details');
          detail.append(node('summary',null,'경로 '+pair.routes.length+'개와 선언 출처'),
            button('직접 의존 항목으로 돌아가기',() => {
              detail.open = false;
              heading.focus();
              heading.scrollIntoView({block:'center'});
            }),...build.lines.map(line => node('p',null,line)));
          pair.routes.forEach((route,i) => detail.append(node('strong',null,'경로 '+(i+1)+' · '+route.title),
            ...route.steps.map(step => node('p',null,step))));
          section.append(node('p',null,'시작 버전 '+pair.rootVersionSha256),
            node('p',null,'도달 버전 '+pair.reachedVersionSha256),detail);
        }
      }
      item.append(section);
    }
  }

  function dependencyComparison(follow, delta, inventory, paths, roots, edges, impact, common, cutView) {
    requireFlow(delta.origin === 'synthetic');
    const notice = new Map([
      ['partial/dependency_gap','수집 공백'],['partial/missing_dependency_mapping','자산 연결 누락'],
      ['partial/late_dependency_call','호출 수집 지연'],['partial/late_dependency_mapping','연결 수집 지연'],
      ['partial/dependency_limit','표시 한도 초과'],['conflict/ambiguous_dependency','연결 근거 상충'],
      ['unknown/unverified_recurrence','선택한 요청 불일치']
    ]).get(delta.status+'/'+delta.reason);
    if (notice) {
      fields(delta,'origin reason status');
      return {notice:'합성 자료 · 하위 서비스 미확인 · '+notice};
    }
    fields(delta,'causation knownAt origin selectedPeerFailure selectedRecurrence services status');
    const {services,selectedPeerFailure:first,selectedRecurrence:last,knownAt} = delta;
    requireFlow(delta.causation === 'unknown' && knownAt === follow.knownAt &&
      canonical(first) === canonical(follow.selectedPeerFailure) && last.outcome === 'failure' &&
      follow.deployments.some(d => d.references.some(r => canonical(r) === canonical(last))) &&
      Array.isArray(services) && services.length <= 50 && delta.status === (services.length ? 'complete' : 'empty'));
    const seen = new Set(), calls = new Set();
    const labels = {deployment:'배포',buildIdentity:'빌드',workload:'워크로드',asset:'자산',generation:'세대'};
    const sources = {...labels,call:'호출',callSource:'호출 출처',linkSource:'연결 출처',assetSource:'자산 출처'};
    const groups = services.map(row => {
      const {before,after,serviceSha256:id} = row;
      requireFlow(digestValid(id) && !seen.has(id) && Array.isArray(before) && Array.isArray(after) &&
        before.length + after.length > 0 && before.length + after.length <= 50);
      seen.add(id);
      const both = before.length && after.length;
      fields(row,both ? 'after before bindingsChanged changed observation serviceSha256' : 'after before observation serviceSha256');
      requireFlow(row.observation === (both ? 'both' : before.length ? 'before_only' : 'after_only'));
      const lines = ['서비스 '+id];
      for (const [items,parent,side] of [[before,first,'첫 실패'],[after,last,'재실패']]) {
        for (const call of items) {
          fields(call,'assetSha256 assetSourceSha256 buildIdentitySha256 callSha256 callSourceSha256 collectedAt deploymentSha256 generationSha256 linkSourceSha256 occurredAt workloadSha256');
          const key = call.callSourceSha256+'/'+call.callSha256;
          requireFlow(!calls.has(key) && calls.size < 50 && call.occurredAt === parent.occurredAt &&
            Number.isSafeInteger(call.collectedAt) && call.occurredAt <= call.collectedAt && call.collectedAt <= knownAt);
          calls.add(key);
          lines.push(side+' · 호출 시각 '+call.occurredAt+' · 수집 시각 '+call.collectedAt);
          for (const [field,label] of Object.entries(sources)) {
            const digest = call[field+'Sha256'];
            requireFlow(digestValid(digest));
            lines.push(label+' '+digest);
          }
        }
      }
      let title = before.length ? '첫 실패에서만 관측' : '재실패에서만 관측';
      if (both) {
        const values = (items,keys) => [...new Set(items.map(c => keys.map(k => c[k+'Sha256']).join('/')))].sort();
        const differs = keys => canonical(values(before,keys)) !== canonical(values(after,keys));
        const keys = Object.keys(labels), changed = keys.filter(k => differs([k]));
        requireFlow(canonical(row.changed) === canonical(changed) && row.bindingsChanged === differs(keys));
        title = '공통 호출 · '+(changed.length ? changed.map(k => labels[k]).join('·')+' 변경' :
          row.bindingsChanged ? '연결 조합 변경' : '연결 동일');
      }
      return {title:title+' · '+id.slice(0,10),lines};
    });
    if (inventory !== undefined) {
      const detail = componentDeltaView(delta,inventory);
      if (detail.notice) return detail;
      if (paths !== undefined) {
        if (!detail.rows.length) return {notice:'합성 명세의 구성요소가 0건이라 의존 경로를 비교할 수 없습니다.'};
        const view = dependencyPaths(inventory,paths);
        if (view.notice) return view;
        if (roots === undefined) detail.rows[view.index].paths = view.sides;
        else if (roots.status === 'complete') {
          const row = detail.rows[view.index];
          row.roots = dependencyRoots(paths,roots,view.sides);
          if (edges !== undefined) {
            if (edges.status !== 'complete') {
              if (['unverified_root','unverified_roots','unverified_paths'].includes(edges.reason)) {
                fields(edges,'origin reason status');
                requireFlow(edges.origin === 'synthetic' && edges.status === 'unknown');
                return {notice:'합성 자료 · 선택한 직접 의존 항목 또는 경로 불일치 · 실행 여부와 장애 원인은 미확인입니다.'};
              }
              return dependencyPaths(inventory,edges);
            }
            row.edges = dependencyEdges(paths,roots,edges,view.sides);
            if (impact !== undefined) {
              if (impact.status !== 'complete') {
                if (['unverified_edges','unverified_edge'].includes(impact.reason)) {
                  fields(impact,'origin reason status');
                  requireFlow(impact.origin === 'synthetic' && impact.status === 'unknown');
                  return {notice:'합성 자료 · 선택한 패키지 연결 불일치 · 실행 여부와 장애 영향은 미확인입니다.'};
                }
                return dependencyPaths(inventory,impact);
              }
              attachBypasses(row.edges,paths,edges,impact);
              if (common !== undefined) {
                if (common.status !== 'complete') {
                  if (common.reason === 'unverified_paths') {
                    fields(common,'origin reason status');
                    requireFlow(common.origin === 'synthetic' && common.status === 'unknown');
                    return {notice:'합성 자료 · 공통 연결의 원본 경로 불일치 · 장애 영향은 미확인입니다.'};
                  }
                  return dependencyPaths(inventory,common);
                }
                row.common = commonEdgeVersions(paths,common);
                if (cutView) {
                  const {inputs,source,result} = cutView;
                  const merged = inputs.componentDependencyComponentPaths;
                  for (const page of [merged,source,result]) {
                    if (page.status !== 'complete') {
                      if (['unverified_cut','unverified_common_edges','unverified_paths'].includes(page.reason))
                        return {notice:'합성 자료 · 공통 연결 불일치 · 배포와 자산은 미확인입니다.'};
                      return dependencyPaths(inventory,page);
                    }
                  }
                  const mergedView = dependencyPaths(inventory,merged);
                  requireFlow(mergedView.index === view.index);
                  const changes = inputs.componentDependencyEdgeChanges;
                  dependencyRoots(merged,inputs.componentDependencyRootChanges,mergedView.sides);
                  const compared = dependencyEdges(merged,inputs.componentDependencyRootChanges,changes,mergedView.sides);
                  attachBypasses(compared,merged,changes,inputs.componentDependencyEdgeImpact);
                  row.cut = cutAssetComparison(merged,source,result);
                  if (cutView.contacts) row.cutContacts = cutContactLines(row.cut,cutView.contacts);
                  if (cutView.siblings) row.siblings = siblingLines(row.cut,cutView.siblings,cutView.requests,cutView.spans,cutView.events,cutView.consumers);
                }
              }
            }
          }
        }
        else {
          if (roots.reason === 'unverified_paths') {
            fields(roots,'origin reason status');
            requireFlow(roots.origin === 'synthetic' && roots.status === 'unknown');
            return {notice:'합성 자료 · 선택한 의존 경로 불일치 · 실행 여부와 장애 원인은 미확인입니다.'};
          }
          return dependencyPaths(inventory,roots);
        }
      }
      groups[detail.index].inventory = detail;
    }
    return {groups,selection:canonical(last)};
  }

  function serviceRecurrence(owner, history, follow, delta, inventory, paths, roots, edges, impact, common, cutView) {
    const view = serviceDestinations(owner,history);
    if (view.notice) return view;
    requireFlow(follow.origin === 'synthetic');
    const reason = new Map([
      ['partial/followup_gap','수집 공백'],['partial/late_followup','수집 지연'],
      ['partial/followup_limit','표시 한도 초과'],['partial/unmatched_followup_binding','배포 연결 불일치'],
      ['conflict/conflicting_followup','요청 기록 상충']
    ]).get(follow.status+'/'+follow.reason);
    if (reason) return {notice:'합성 자료 · 후속 요청 미확인 · '+reason};
    fields(follow,'causation deployments knownAt origin selectedEvent selectedPeerFailure status');
    const failure = history.selectedPeerFailure;
    const bindings = history.atInvestigation;
    const pending = new Set(bindings.map(b => b.deploymentSha256));
    requireFlow(follow.causation === 'unknown' && history.knownAt === follow.knownAt &&
      canonical(follow.selectedEvent) === canonical(history.selectedEvent) &&
      canonical(follow.selectedPeerFailure) === canonical(failure) &&
      Array.isArray(follow.deployments) && follow.deployments.length === pending.size);
    const comparison = delta && dependencyComparison(follow,delta,inventory,paths,roots,edges,impact,common,cutView);
    if (comparison?.notice) return comparison;
    const key = r => r.sourceSha256+'/'+r.referenceSha256;
    const seen = new Set([key(failure)]);
    for (const row of follow.deployments) {
      fields(row,'buildIdentitySha256 deploymentSha256 failures references successes');
      const indices = bindings.flatMap((b,i) => b.deploymentSha256 === row.deploymentSha256 ? [i] : []);
      requireFlow(pending.delete(row.deploymentSha256) && indices.every(i =>
        bindings[i].buildIdentitySha256 === row.buildIdentitySha256) &&
        Array.isArray(row.references) && row.references.length <= 50);
      let failures = 0;
      const requests = row.references.map(r => {
        fields(r,'assetSha256 collectedAt generationSha256 occurredAt outcome referenceSha256 sourceSha256 workloadSha256');
        requireFlow(digestValid(r.sourceSha256) && digestValid(r.referenceSha256) &&
          !seen.has(key(r)) && seen.size <= 50 && ['success','failure'].includes(r.outcome) &&
          Number.isSafeInteger(r.occurredAt) && Number.isSafeInteger(r.collectedAt) &&
          failure.occurredAt < r.occurredAt && r.occurredAt <= r.collectedAt && r.collectedAt <= follow.knownAt &&
          indices.some(i => {
            const b = bindings[i];
            return b.validFrom <= r.occurredAt && b.assetSha256 === r.assetSha256 &&
              b.generationSha256 === r.generationSha256 && b.workloadSha256 === r.workloadSha256;
          }));
        seen.add(key(r));
        if (r.outcome === 'failure') failures++;
        return {dependencies:comparison?.selection === canonical(r) ? comparison.groups : undefined,
          title:(r.outcome === 'failure' ? '재실패' : '성공')+' 요청 · 시각 '+r.occurredAt,
          lines:['수집 시각 '+r.collectedAt,'요청 '+r.referenceSha256,'요청 출처 '+r.sourceSha256,
            '요청 자산 '+r.assetSha256,'요청 세대 '+r.generationSha256]};
      });
      requireFlow(row.failures === failures && row.successes === requests.length - failures);
      for (const i of indices) {
        view.choices[i].title += ' · 배포 전체 성공 '+row.successes+'건 · 재실패 '+failures+'건';
        view.choices[i].requests = requests;
      }
    }
    requireFlow(follow.status === (seen.size > 1 ? 'complete' : 'empty'));
    view.lines.unshift('같은 작업의 후속 요청을 배포별로 비교합니다. 사건과의 인과관계는 미확인입니다.');
    return view;
  }

  function attachEventHandoff(result,view,request) {
    const section = node('details');
    const move = button('근거가 된 실패 요청으로 이동', () => {
      for (let el = request.closest('details'); el; el = el.parentElement.closest('details')) el.open = true;
      request.focus();
      request.scrollIntoView({block:'center'});
    });
    section.append(node('summary',null,view.title),...view.lines.map(line => node('p',null,line)));
    if (view.choices) {
      for (const choice of view.choices) {
        const detail = node('details');
        const heading = node('summary',null,choice.title);
        detail.append(heading);
        for (const item of choice.requests || []) {
          const evidence = node('details');
          const requestHeading = node('summary',null,item.title);
          evidence.append(requestHeading);
          if (item.dependencies) {
            evidence.append(muted('실측 자료는 하위 호출을 확인할 범위가 부족합니다.'),
              node('p',null,'합성 자료 · 하위 서비스 '+item.dependencies.length+'건 · 한쪽에서만 관측한 호출은 시작이나 중단을 뜻하지 않습니다.'));
            for (const group of item.dependencies) {
              const calls = node('details');
              const callHeading = node('summary',null,group.title);
              calls.append(callHeading);
              if (group.inventory) {
                const {rows,sources} = group.inventory;
                const panel = node('details');
                panel.append(node('summary',null,'두 빌드의 구성요소 비교 · '+rows.length+'건'),
                  muted('합성 명세 기준입니다. 실측 근거가 부족해 구성요소 실행 여부와 장애 원인은 확인할 수 없습니다.'),
                  button('공통 호출로 돌아가기',() => {
                    panel.open = false;
                    callHeading.focus();
                    callHeading.scrollIntoView({block:'center'});
                  }));
                for (const row of [...rows,{title:'빌드와 명세 출처',lines:sources}]) {
                  const item = node('details');
                  item.append(node('summary',null,row.title),...row.lines.map(line => node('p',null,line)));
                  if (row.cut) {
                    appendCutAssets(item,row.cut,row.cutContacts,row.siblings);
                    item.append(node('strong',null,'원래 경로'));
                  }
                  if (row.common) appendCommonEdges(item,row.common,row.edges.sides);
                  if (row.edges) appendDependencyEdges(item,row.edges);
                  if (row.roots) appendDependencyRoots(item,row.roots);
                  if (row.paths) {
                    const paths = node('details');
                    paths.append(node('summary',null,'의존 경로와 선언 출처'),
                      button('선택한 구성요소로 돌아가기',() => {
                        paths.open = false;
                        item.firstElementChild.focus();
                        item.firstElementChild.scrollIntoView({block:'center'});
                      }));
                    for (const side of row.paths) {
                      const build = node('details');
                      build.append(node('summary',null,side.title),...side.lines.map(line => node('p',null,line)));
                      for (const route of side.routes) {
                        const path = node('details');
                        path.append(node('summary',null,route.title),...route.steps.map(step => node('p',null,step)));
                        build.append(path);
                      }
                      paths.append(build);
                    }
                    item.append(paths);
                  }
                  panel.append(item);
                }
                calls.append(panel);
              }
              calls.append(...group.lines.map(line => node('p',null,line)),
                button('재실패 요청으로 돌아가기',() => {
                  calls.open = false;
                  requestHeading.focus();
                  requestHeading.scrollIntoView({block:'center'});
                }));
              evidence.append(calls);
            }
          }
          evidence.append(...item.lines.map(line => node('p',null,line)),
            button('선택한 배포로 돌아가기',() => {
              evidence.open = false;
              heading.focus();
              heading.scrollIntoView({block:'center'});
            }));
          detail.append(evidence);
        }
        detail.append(...choice.lines.map(line => node('p',null,line)),
          button('원래 실패 요청으로 돌아가기',() => move.click()));
        section.append(detail);
      }
      result.append(muted('실측 자료에는 현재 배포를 확인할 범위가 없습니다.'),section);
      return;
    }
    section.append(move);
    result.append(muted('실측 자료에는 자산 담당 팀을 비교할 범위가 없습니다.'),section);
  }

  function sharedFailureEvents(peer, result) {
    const {status,reason,origin} = result;
    requireFlow(origin === 'synthetic' && peer.status === 'complete');
    const notice = new Map([
      ['partial/shared_event_gap','보안 사건이 수집되지 않았습니다.'],
      ['partial/late_shared_event','조사 시각 이후에 수집된 보안 사건이 있습니다.'],
      ['partial/shared_event_limit','보안 사건 표시 한도를 초과했습니다.'],
      ['conflict/conflicting_shared_event','보안 사건의 유효 기간이나 수집 시각이 상충합니다.']
    ]).get(status+'/'+reason);
    if (notice) {
      fields(result,'origin reason status');
      return {notice};
    }
    const {references,count,selectedPeerFailure,status:state,...pins} = result;
    const {references:requests,count:size,success,failure,duplicates,status:parent,...expected} = peer;
    const index = requests.findIndex(row => row.outcome === 'failure' && canonical(row) === canonical(selectedPeerFailure));
    requireFlow(index >= 0 && canonical(pins) === canonical(expected) &&
      Array.isArray(references) && count === references.length && count <= 50 &&
      state === (count ? 'complete' : 'empty'));
    const at = selectedPeerFailure.occurredAt;
    const seen = new Set();
    const lines = references.map((row,i) => {
      fields(row,'knownAt referenceSha256 sourceSha256 validFrom validUntil');
      const {knownAt,referenceSha256,sourceSha256,validFrom,validUntil} = row;
      const key = sourceSha256+'/'+referenceSha256;
      requireFlow(digestValid(referenceSha256) && digestValid(sourceSha256) && !seen.has(key) &&
        [knownAt,validFrom,validUntil].every(Number.isSafeInteger) && validFrom >= 0 &&
        validFrom <= at && at < validUntil && validFrom <= knownAt && knownAt <= peer.knownAt);
      seen.add(key);
      return '사건 '+(i+1)+' · 유효 기간 '+validFrom+' 이상 '+validUntil+' 미만 · 인지 시각 '+knownAt+
        ' · 사건 지문 '+referenceSha256+' · 출처 지문 '+sourceSha256;
    });
    return {index,fromEnd:requests.length-index,title:'실패 요청 '+(index+1)+' · 시각 '+at+'에 겹친 보안 사건',
      lines:['합성 자료 · 확인된 '+count+'건 · 실패와의 인과관계는 미확인입니다.',...lines]};
  }

  function peerOutcomes(users, result) {
    const {status,reason,origin} = result;
    requireFlow(origin === 'synthetic' && users.status === 'complete');
    const notice = new Map([['partial/peer_outcome_gap','공유 배포의 요청이 수집되지 않았습니다.'],
      ['partial/late_peer_outcome','공유 배포의 요청이 조사 시각 이후에 수집됐습니다.'],
      ['partial/peer_outcome_limit','공유 배포의 요청 표시 한도를 초과했습니다.'],
      ['conflict/conflicting_peer_outcome','공유 배포의 요청 결과가 상충합니다.']]).get(status+'/'+reason);
    if (notice) {
      fields(result,'origin reason status');
      return {notice};
    }
    const {references,count,success,failure,duplicates,selectedPeer,status:state,...pins} = result;
    const {references:peers,count:size,status:parent,...expected} = users;
    const index = peers.findIndex(peer => canonical(peer) === canonical(selectedPeer));
    requireFlow(index >= 0 && canonical(pins) === canonical(expected) &&
      Array.isArray(references) && count === references.length && count <= 50 &&
      Number.isSafeInteger(duplicates) && duplicates >= 0 && (count || !duplicates) &&
      state === (count ? 'complete' : 'empty'));
    const at = users.selectedCall.occurredAt;
    const seen = new Set();
    let failures = 0;
    const lines = references.map((row,i) => {
      fields(row,'collectedAt occurredAt operationSha256 outcome referenceSha256 sourceSha256');
      const {collectedAt,occurredAt,operationSha256,outcome,referenceSha256,sourceSha256} = row;
      const key = sourceSha256+'/'+referenceSha256;
      requireFlow([sourceSha256,referenceSha256,operationSha256].every(digestValid) && !seen.has(key) &&
        occurredAt === at && Number.isSafeInteger(collectedAt) && at <= collectedAt && collectedAt <= users.knownAt &&
        ['failure','success'].includes(outcome));
      seen.add(key);
      if (outcome === 'failure') failures++;
      return '요청 '+(i+1)+' · '+(outcome === 'failure' ? '실패' : '성공')+' · 수집 시각 '+collectedAt+
        ' · 요청 지문 '+referenceSha256+' · 작업 지문 '+operationSha256+' · 출처 지문 '+sourceSha256;
    });
    requireFlow(failure === failures && success === count-failures);
    return {title:'공유 배포 '+(index+1)+' · 시각 '+at+'의 요청 결과',
      lines:['합성 자료 · 확인된 '+count+'건 · 성공 '+success+'건 · 실패 '+failure+'건 · 중복 제외 '+duplicates+'건',
        '동시 실패만으로 장애 전파를 판단할 수 없습니다.','배포 지문 '+selectedPeer.deploymentSha256,...lines]};
  }

  function sharedUsers(contacts, result) {
    const {status,origin} = result;
    requireFlow(origin === 'synthetic' && contacts.origin === origin);
    const notice = new Map([['partial/shared_mapping_gap','공유 관계 수집 누락'],
      ['partial/late_shared_mapping','조사 시각 이후 수집'],['partial/shared_limit','공유 관계 표시 한도 초과'],
      ['conflict/ambiguous_shared_build','공유 배포의 빌드가 상충합니다.']]).get(status+'/'+result.reason);
    const lines = ['합성 자료 · 조사 시각 '+contacts.knownAt+' · 장애 전파는 미확인입니다.'];
    if (notice) {
      fields(result,'origin reason status');
      return [...lines,notice];
    }
    const {references,count,generationSha256,propagation,status:state,...pins} = result;
    const {serviceTeams,assetOwners,actualOwnership,status:contactState,...expected} = contacts;
    requireFlow(canonical(pins) === canonical(expected) && propagation === 'unknown' && digestValid(generationSha256) &&
      Array.isArray(references) && references.length === count && count <= 50 && state === (count ? 'complete' : 'empty'));
    lines.push('공유 관계 · 확인된 '+count+'건','자원 세대 지문 '+generationSha256);
    const seen = new Set(), builds = new Map();
    for (const row of references) {
      fields(row,'assetKind assetKnownAt assetSourceSha256 buildIdentitySha256 deploymentSha256 linkKnownAt linkSourceSha256 serviceSha256 validFrom validUntil workloadSha256');
      const {serviceSha256,buildIdentitySha256,deploymentSha256,workloadSha256,assetKind,
        linkSourceSha256,assetSourceSha256,linkKnownAt,assetKnownAt,validFrom,validUntil} = row;
      const key = [serviceSha256,deploymentSha256,workloadSha256].join('/');
      requireFlow([serviceSha256,buildIdentitySha256,deploymentSha256,workloadSha256,linkSourceSha256,assetSourceSha256].every(digestValid) &&
        ['observed','declared'].includes(assetKind) && !seen.has(canonical(row)) &&
        (!builds.has(key) || builds.get(key) === buildIdentitySha256) &&
        [validFrom,validUntil,linkKnownAt,assetKnownAt].every(t => Number.isSafeInteger(t) && t >= 0) &&
        validFrom <= contacts.selectedCall.occurredAt && contacts.selectedCall.occurredAt < validUntil &&
        Math.max(linkKnownAt,assetKnownAt) <= contacts.knownAt);
      builds.set(key,buildIdentitySha256);
      seen.add(canonical(row));
      lines.push('공유 배포 '+seen.size,'서비스 지문 '+serviceSha256,'빌드 지문 '+buildIdentitySha256,'배포 지문 '+deploymentSha256,
        '워크로드 지문 '+workloadSha256,'유효 기간 '+validFrom+' 이상 '+validUntil+' 미만',
        '배포 연결 출처 지문 '+linkSourceSha256+' · 수집 시각 '+linkKnownAt,
        (assetKind === 'observed' ? '관측' : '신고')+' 자산 출처 지문 '+assetSourceSha256+' · 수집 시각 '+assetKnownAt);
    }
    return lines;
  }

  function downstreamContacts(page, result) {
    if (page.status !== 'complete') return null;
    const {selectedCall,serviceTeams,assetOwners,status,actualOwnership,...pins} = result;
    const {references,count,status:callStatus,...expected} = page;
    const index = references.findIndex(ref => canonical(ref) === canonical(selectedCall));
    requireFlow(callStatus === 'complete' && page.origin === 'synthetic' && index >= 0 &&
      actualOwnership === 'unknown' && canonical(pins) === canonical(expected));
    const lines = ['합성 자료 · 조사 시각 '+page.knownAt+' · 실제 소유권과 장애 원인은 미확인입니다.',
      '호출 지문 '+selectedCall.callSha256,'호출 출처 지문 '+selectedCall.callSourceSha256];
    contactRegister(lines,serviceTeams,false,selectedCall,page.knownAt);
    contactRegister(lines,assetOwners,true,selectedCall,page.knownAt);
    const states = new Set([serviceTeams.status,assetOwners.status]);
    requireFlow(status === (states.has('partial') ? 'partial' : states.has('conflict') ? 'conflict' :
      states.size === 1 && states.has('empty') ? 'empty' : 'complete'));
    return {callNumber:index+1,title:'하위 호출 '+(index+1)+' · 담당 팀과 자산 소유권 주장',lines};
  }

  function changeOutcomes(page, result) {
    requireFlow(page.origin === 'synthetic' && page.status === 'complete' && result.origin === 'synthetic');
    if (result.reason) {
      fields(result,'origin reason status');
      const message = new Map([
        ['partial/outcome_gap','요청 결과 수집 누락'],['partial/late_outcome','조사 시점 이후에 수집된 요청이 있습니다.'],
        ['partial/outcome_limit','요청 표시 한도 초과'],['conflict/conflicting_outcome','같은 요청의 결과가 서로 다릅니다.']
      ]).get(result.status+'/'+result.reason);
      requireFlow(message);
      return {title:message,lines:[]};
    }
    const {before,after,operationSha256,status,...context} = result;
    requireFlow(digestValid(operationSha256) && canonical({...context,status:'complete'}) === canonical(page));
    const seen = new Set();
    const failures = new Map();
    const lines = ['합성 자료 · 변경과 실패의 인과관계 및 장애 해소 여부는 미확인입니다.',
      '작업 지문 '+operationSha256,'시각은 유닉스 초이며 구간의 끝은 포함하지 않습니다.'];
    for (const side of [before,after]) {
      fields(side,'end failure references start success');
      const {start,end,success,failure,references} = side;
      requireFlow([start,end].every(Number.isSafeInteger) && start >= 0 && start < end &&
        (side === before ? start <= page.deploymentAt && page.deploymentAt < end && end <= page.replacementAt :
          start === page.replacementAt && end <= page.knownAt+1) &&
        Array.isArray(references) && seen.size+references.length <= 50);
      let failed = 0;
      lines.push((side === before ? '교체 전 ' : '교체 후 ')+start+'~'+end+' · 성공 '+success+'건 · 실패 '+failure+'건');
      for (const row of references) {
        fields(row,'collectedAt occurredAt outcome referenceSha256 sourceSha256');
        const {collectedAt,occurredAt,outcome,referenceSha256,sourceSha256} = row;
        const key = sourceSha256+referenceSha256;
        requireFlow(digestValid(sourceSha256) && digestValid(referenceSha256) && !seen.has(key) &&
          [occurredAt,collectedAt].every(Number.isSafeInteger) && start <= occurredAt && occurredAt < end &&
          occurredAt <= collectedAt && collectedAt <= page.knownAt && ['failure','success'].includes(outcome));
        seen.add(key);
        if (outcome === 'failure') failed++;
        lines.push((outcome === 'failure' ? '실패' : '성공')+' · 발생 '+occurredAt+' · 수집 '+collectedAt,
          '요청 지문 '+referenceSha256,'출처 지문 '+sourceSha256);
        if (outcome === 'failure') failures.set(row,lines.length-1);
      }
      requireFlow(failure === failed && success === references.length-failed);
    }
    requireFlow(status === (seen.size ? 'complete' : 'empty'));
    return {title:'교체 전후 요청 결과 · '+(seen.size ? seen.size+'건' : '확인된 0건'),lines,failures};
  }

  function changeReplacement(page, result) {
    requireFlow(page.origin === 'synthetic' && result.origin === 'synthetic' && page.status === 'complete');
    if (result.reason) {
      fields(result,'origin reason status');
      const reason = new Map([
        ['empty/no_replacement','후속 배포 없음'],['conflict/ambiguous_replacement','같은 시각에 후속 배포 후보가 여럿입니다.'],
        ['partial/replacement_gap','교체 기록 수집 누락'],['partial/late_replacement','조사 시점 이후 교체'],
        ['partial/missing_manifest','빌드 명세 누락'],['partial/late_manifest','조사 시점 이후 명세 수집'],
        ['partial/late_link','조사 시점 이후 연결 수집'],['partial/deployment_gap','배포 수집 누락'],
        ['partial/missing_asset','자산 누락'],['partial/asset_gap','자산 연결 미확인'],
        ['partial/late_asset','조사 시점 이후 자산 수집'],['partial/deployment_limit','표시 한도 초과']
      ]).get(result.status+'/'+result.reason);
      requireFlow(reason);
      return {title:reason,lines:[]};
    }
    const {references:rows,count:total,...expected} = page;
    const {references,count,selectedDeployment:before,replacementAt,changeState,rollbackIntent,incidentResolution,...context} = result;
    requireFlow(canonical(context) === canonical(expected) && total === rows.length &&
      Array.isArray(references) && count === references.length && count > 0 && count <= 50 &&
      Number.isSafeInteger(replacementAt) && page.deploymentAt < replacementAt && replacementAt <= page.knownAt &&
      ['retained','excluded'].includes(changeState) && rollbackIntent === 'unknown' && incidentResolution === 'unknown');
    const index = rows.findIndex(row => canonical(row) === canonical(before));
    requireFlow(index >= 0);
    const lines = ['합성 자료 · '+(changeState === 'retained' ? '변경 유지' : '변경 제외'),
      '롤백 의도와 장애 해소 여부는 미확인입니다.','교체 시각 '+replacementAt+' (유닉스 초)',
      '교체 전',...deploymentLines(before,page.knownAt,new Set())];
    const seen = new Set();
    references.forEach((ref,i) => {
      requireFlow(ref.serviceSha256 === before.serviceSha256 && ref.buildIdentitySha256 !== before.buildIdentitySha256 &&
        ['deploymentSha256','buildIdentitySha256','workloadSha256','manifestSourceSha256','manifestKnownAt',
          'linkSourceSha256','linkKnownAt'].every(key => ref[key] === references[0][key]));
      lines.push('교체 후 · 자산 '+(i+1),...deploymentLines(ref,page.knownAt,seen));
    });
    return {title:'배포와 자산 '+(index+1)+' · 후속 빌드 비교',lines};
  }

  function changeDeployments(page, result) {
    requireFlow(page.origin === 'synthetic' && result.origin === 'synthetic');
    if (result.reason) {
      fields(result,'origin reason status');
      const reason = new Map([['missing_manifest','빌드 명세 누락'],['late_manifest','조사 시점 이후 명세 수집'],
        ['deployment_gap','배포 수집 누락'],['repository_gap','저장소 미확인'],['late_link','조사 시점 이후 연결 수집'],
        ['missing_asset','자산 누락'],['asset_gap','자산 연결 미확인'],['late_asset','조사 시점 이후 자산 수집'],
        ['deployment_limit','표시 한도 초과']]).get(result.reason);
      requireFlow(reason && result.status === 'partial');
      return {title:'배포 비교 미확인 · '+reason,lines:[]};
    }
    const {references:changes,count:total,status:state,...expected} = page;
    const {references,count,status,selectedChange,repositorySha256,deploymentAt,...context} = result;
    requireFlow(state === 'complete' && total === changes.length && canonical(expected) === canonical(context) &&
      digestValid(repositorySha256) && deploymentAt === page.selectedRequest.occurredAt &&
      Array.isArray(references) && count === references.length && count <= 50 &&
      status === (count ? 'complete' : 'empty'));
    const index = changes.findIndex(row => canonical(row) === canonical(selectedChange));
    requireFlow(index >= 0);
    const seen = new Set();
    const lines = ['합성 자료 · 장애 전파는 미확인입니다.','변경 지문 '+selectedChange.changeSha256,
      '저장소 지문 '+repositorySha256,'기준 시각 '+deploymentAt+' · 조사 시각 '+page.knownAt+' (유닉스 초)'];
    references.forEach((ref,i) => {
      requireFlow(ref.buildIdentitySha256 !== page.selectedImpact.buildIdentitySha256);
      lines.push('배포와 자산 '+(i+1),...deploymentLines(ref,page.knownAt,seen));
    });
    return {title:'변경 '+(index+1)+' · 다른 빌드의 배포와 자산 비교 '+count+'건',lines};
  }

  function siteChanges(page, result) {
    requireFlow(page.origin === 'synthetic' && result.origin === 'synthetic');
    if (result.reason) {
      fields(result,'origin reason status');
      const label = new Map([['change_gap','변경 수집 누락'],['change_manifest_gap','빌드 명세 누락'],
        ['change_manifest_late','조사 시점 이후 명세 수집'],['change_late','조사 시점 이후 변경 수집'],
        ['change_limit','표시 한도 초과']]).get(result.reason);
      requireFlow(label && result.status === 'partial');
      return {title:'빌드 변경 미확인 · '+label,lines:[]};
    }
    const {selectedSite,changeManifest,references,count,status,...context} = result;
    const {references:sites,count:total,status:state,...expected} = page;
    requireFlow(state === 'complete' && total === sites.length && canonical(context) === canonical(expected));
    const index = sites.findIndex(site => canonical(site) === canonical(selectedSite));
    requireFlow(index >= 0 && Array.isArray(references) && count === references.length && count <= 50 &&
      status === (count ? 'complete' : 'empty') && new Set(references.map(row => canonical(row))).size === count);
    function source(row) {
      requireFlow(digestValid(row.sourceSha256) && Number.isSafeInteger(row.collectedAt) &&
        row.collectedAt >= 0 && row.collectedAt <= page.knownAt);
      return '수집 시각 '+row.collectedAt+' (유닉스 초) · 출처 지문 '+row.sourceSha256;
    }
    fields(changeManifest,'collectedAt sourceSha256');
    const lines = ['지연 원인은 미확인입니다.','빌드 명세 · '+source(changeManifest)];
    references.forEach((row,i) => {
      fields(row,'changeSha256 collectedAt sourceSha256');
      requireFlow(digestValid(row.changeSha256));
      lines.push('변경 '+(i+1)+' · 지문 '+row.changeSha256,source(row));
    });
    return {title:'호출 지점 '+(index+1)+' · 빌드에 포함된 변경 '+count+'건',lines};
  }

  function callerSites(page, result) {
    requireFlow(result.origin === 'synthetic');
    if (result.reason) {
      fields(result,'origin reason status');
      const reason = new Map([['site_gap','호출 지점 수집 누락'],['call_gap','호출 관계 수집 누락'],
        ['site_late','조사 시점 이후 수집'],['site_limit','호출 지점 표시 한도 초과']]).get(result.reason);
      requireFlow(result.status === 'partial' && reason);
      return {title:'호출 지점 미확인 · '+reason,lines:[]};
    }
    const {selectedCaller,references,count,status,...context} = result;
    const {references:callers,count:total,status:state,...expected} = page;
    requireFlow(state === 'complete' && total === callers.length && canonical(context) === canonical(expected));
    const index = callers.findIndex(row => canonical(row) === canonical(selectedCaller));
    requireFlow(index >= 0 && Array.isArray(references) && count === references.length && count <= 50 &&
      status === (count ? 'complete' : 'empty') && new Set(references.map(row => canonical(row))).size === count);
    const lines = ['호출 메서드 지문 '+selectedCaller.methodSha256,'지연 원인은 미확인입니다.'];
    references.forEach((row,i) => {
      fields(row,'collectedAt locationSha256 sourceSha256');
      requireFlow(digestValid(row.locationSha256) && digestValid(row.sourceSha256) &&
        Number.isSafeInteger(row.collectedAt) && row.collectedAt <= page.knownAt &&
        BigInt(row.collectedAt)*1000000000n >= BigInt(page.selectedSegment.startUnixNano));
      lines.push('호출 지점 '+(i+1)+' · 수집 시각 '+row.collectedAt+' (유닉스 초)',
        '위치 지문 '+row.locationSha256,'지점 출처 지문 '+row.sourceSha256);
    });
    return {title:'직접 호출자 '+(index+1)+' · 호출 지점 '+count+'건',lines};
  }

  function methodCallers(page, result) {
    requireFlow(result.origin === 'synthetic' && page.origin === 'synthetic');
    if (result.reason) {
      fields(result,'origin reason status');
      const reason = new Map([['call_gap','호출 관계 수집 누락'],['method_gap','메서드 수집 누락'],
        ['call_limit','호출 관계 표시 한도 초과']]).get(result.reason);
      requireFlow(result.status === 'partial' && reason);
      return {title:'직접 호출자 미확인 · '+reason,lines:[]};
    }
    fields(result,'causation count end execution knownAt origin propagation references selectedComponent selectedEvent selectedImpact selectedMethod selectedRequest selectedSegment start status validAt');
    const {references,count,selectedMethod} = result;
    const index = page.references.findIndex(row => canonical(row) === canonical(selectedMethod));
    requireFlow(index >= 0 && ['selectedSegment','selectedEvent','selectedComponent','selectedImpact','selectedRequest',
      'start','end','knownAt','validAt','execution','propagation','causation'].every(k => canonical(result[k]) === canonical(page[k])) &&
      Array.isArray(references) && count === references.length && count <= 50 &&
      result.status === (count ? 'complete' : 'empty') && new Set(references.map(row => canonical(row))).size === count);
    const lines = ['호출 대상 메서드 지문 '+selectedMethod.methodSha256,'지연 원인은 미확인입니다.'];
    references.forEach((row,i) => {
      fields(row,'collectedAt methodSha256 moduleSha256 sourceSha256');
      requireFlow([row.methodSha256,row.moduleSha256,row.sourceSha256].every(digestValid) &&
        Number.isSafeInteger(row.collectedAt) && row.collectedAt <= page.knownAt &&
        BigInt(row.collectedAt)*1000000000n >= BigInt(page.selectedSegment.startUnixNano));
      lines.push('직접 호출자 '+(i+1)+' · 수집 시각 '+row.collectedAt+' (유닉스 초)',
        '호출 모듈 지문 '+row.moduleSha256,'호출 메서드 지문 '+row.methodSha256,'호출 출처 지문 '+row.sourceSha256);
    });
    return {title:'관측 메서드 '+(index+1)+' · 직접 호출자 '+count+'건',lines};
  }

  function segmentMethods(page, result) {
    requireFlow(page.status === 'complete' && result.origin === 'synthetic');
    if (result.reason) {
      fields(result,'origin reason status');
      const reason = new Map([['method_gap','메서드 수집 누락'],['trace_gap','추적 자료 누락'],
        ['mapping_gap','소스 연결 자료 누락'],['method_limit','메서드 표시 한도 초과'],
        ['mapping_limit','소스 위치 표시 한도 초과']]).get(result.reason);
      requireFlow(result.status === 'partial' && reason);
      return {title:'관측 메서드 미확인 · '+reason,lines:[]};
    }
    fields(result,'causation count end execution knownAt origin propagation references selectedComponent selectedEvent selectedImpact selectedRequest selectedSegment start status validAt');
    const {selectedSegment,references,count} = result;
    const index = page.references.findIndex(r => canonical(r) === canonical(selectedSegment));
    requireFlow(index >= 0 && ['origin','selectedEvent','selectedComponent','selectedImpact','selectedRequest',
      'start','end','knownAt','validAt','execution','propagation','causation'].every(k => canonical(result[k]) === canonical(page[k])) &&
      Array.isArray(references) && count === references.length && count <= 50);
    const lines = ['선택 구간 지문 '+selectedSegment.referenceSha256];
    const seen = new Set();
    let partial = false;
    for (const r of references) {
      fields(r,'collectedAt locations mapping methodSha256 moduleSha256 sourceSha256');
      const key = [r.moduleSha256,r.methodSha256,r.sourceSha256,r.collectedAt].join('/');
      requireFlow(!seen.has(key) && [r.moduleSha256,r.methodSha256,r.sourceSha256].every(digestValid) &&
        Number.isSafeInteger(r.collectedAt) && r.collectedAt <= page.knownAt &&
        BigInt(r.collectedAt)*1000000000n >= BigInt(selectedSegment.startUnixNano) &&
        Array.isArray(r.locations) && r.locations.length <= 50);
      seen.add(key);
      const locations = new Set(r.locations.map(l => l.locationSha256));
      requireFlow(r.mapping === (!locations.size ? 'unknown' : locations.size === 1 ? 'matched' : 'conflict') &&
        new Set(r.locations.map(l => canonical(l))).size === r.locations.length);
      partial ||= r.mapping !== 'matched';
      lines.push('관측 메서드 '+seen.size+' · '+({unknown:'소스 위치 미확인',matched:'소스 위치 확인',conflict:'소스 위치 충돌'})[r.mapping],
        '메서드 지문 '+r.methodSha256,'모듈 지문 '+r.moduleSha256,'관측 출처 지문 '+r.sourceSha256);
      for (const l of r.locations) {
        fields(l,'knownAt locationSha256 sourceSha256');
        requireFlow(digestValid(l.locationSha256) && digestValid(l.sourceSha256) &&
          Number.isSafeInteger(l.knownAt) && l.knownAt <= page.knownAt);
        lines.push('소스 위치 지문 '+l.locationSha256,'위치 출처 지문 '+l.sourceSha256);
      }
    }
    requireFlow(result.status === (partial ? 'partial' : count ? 'complete' : 'empty'));
    return {index,title:'선택 구간 '+(index+1)+' · 관측 메서드 '+count+'건'+(partial ? ' · 위치 확인 필요' : ''),lines};
  }

  function requestSegments(page, result, methods) {
    requireFlow(page.status === 'complete' && result.origin === 'synthetic');
    if (result.status === 'partial') {
      fields(result,'origin reason status');
      const reason = new Map([['trace_gap','추적 자료 누락'],['incomplete_trace','부분 수집'],
        ['late_segment','조사 시점 이후 수집'],['conflicting_segment','구간 충돌'],['segment_limit','표시 한도 초과']]).get(result.reason);
      requireFlow(reason);
      return {title:'관측 구간 미확인 · '+reason,lines:[]};
    }
    fields(result,'causation count end execution knownAt origin propagation references selectedComponent selectedEvent selectedImpact selectedRequest start status validAt');
    const {selectedRequest,references,count} = result;
    requireFlow(['origin','selectedEvent','selectedComponent','selectedImpact','start','end','knownAt',
      'validAt','execution','propagation','causation'].every(k => canonical(result[k]) === canonical(page[k])) &&
      page.references.some(r => canonical(r) === canonical(selectedRequest)) &&
      Array.isArray(references) && references.length === count && count <= 50 &&
      result.status === (count ? 'complete' : 'empty'));
    const seen = new Set();
    let max = -1n;
    for (const r of references) {
      fields(r,'collectedAt durationNs endUnixNano longest referenceSha256 sourceSha256 startUnixNano');
      const key = r.sourceSha256+r.referenceSha256;
      requireFlow(digestValid(r.sourceSha256) && digestValid(r.referenceSha256) && !seen.has(key) &&
        Number.isSafeInteger(r.collectedAt) && r.collectedAt <= page.knownAt &&
        [r.startUnixNano,r.endUnixNano,r.durationNs].every(x => typeof x === 'string' && /^(0|[1-9][0-9]{0,24})$/.test(x)));
      seen.add(key);
      const start = BigInt(r.startUnixNano), end = BigInt(r.endUnixNano), duration = BigInt(r.durationNs);
      requireFlow(BigInt(selectedRequest.occurredAt)*1000000000n <= start &&
        end <= BigInt(r.collectedAt)*1000000000n && end-start === duration);
      if (duration > max) max = duration;
    }
    const lines = ['선택 요청 지문 '+selectedRequest.referenceSha256,'선택 요청 출처 지문 '+selectedRequest.sourceSha256,
      '지연 원인은 미확인입니다.'];
    for (const [i,r] of references.entries()) {
      const label = methods ? ' · 구간 '+(i+1)+(i === methods.index ? ' 선택' : ' 메서드 미조회') : '';
      requireFlow(r.longest === (BigInt(r.durationNs) === max));
      lines.push((r.longest ? '최장 관측 구간' : '관측 구간')+' · '+r.durationNs+'나노초'+label,
        '구간 지문 '+r.referenceSha256,'구간 출처 지문 '+r.sourceSha256);
    }
    return {title:'선택 요청의 관측 구간 '+count+'건',lines};
  }

  function impactRequests(impact, view, result) {
    requireFlow(result.origin === 'synthetic' && impact.status === 'complete');
    if (result.status === 'partial') {
      fields(result,'origin reason status');
      const reason = new Map([['request_gap','부분 수집 또는 누락'],['late_request','조사 이후 수집'],
        ['conflicting_request','시각 충돌'],['request_limit','표시 한도 초과']]).get(result.reason);
      requireFlow(reason);
      view.lines.push('배포별 요청 미확인 · '+reason);
      return;
    }
    fields(result,'causation count end execution knownAt origin propagation references selectedComponent selectedEvent selectedImpact start status validAt');
    const {start,end,references,count,selectedEvent} = result;
    const index = impact.references.findIndex(r => canonical(r) === canonical(result.selectedImpact));
    requireFlow(index >= 0 && ['selectedEvent','selectedComponent','validAt','knownAt','execution','propagation','causation']
      .every(k => canonical(result[k]) === canonical(impact[k])) &&
      Number.isSafeInteger(start) && Number.isSafeInteger(end) && selectedEvent.validFrom <= start &&
      start <= impact.validAt && impact.validAt < end && end <= selectedEvent.validUntil &&
      Array.isArray(references) && references.length === count && count <= 50 &&
      result.status === (count ? 'complete' : 'empty'));
    const seen = new Set();
    const lines = ['유효 구간 '+start+' 이상 '+end+' 미만'];
    for (const ref of references) {
      fields(ref,'collectedAt occurredAt referenceSha256 sourceSha256');
      const key = ref.sourceSha256+ref.referenceSha256;
      requireFlow(digestValid(ref.sourceSha256) && digestValid(ref.referenceSha256) && !seen.has(key) &&
        Number.isSafeInteger(ref.occurredAt) && Number.isSafeInteger(ref.collectedAt) &&
        start <= ref.occurredAt && ref.occurredAt < end && ref.occurredAt <= ref.collectedAt &&
        ref.collectedAt <= impact.knownAt);
      seen.add(key);
      lines.push('발생 시각 '+ref.occurredAt+' · 수집 시각 '+ref.collectedAt,
        '요청 지문 '+ref.referenceSha256,'요청 출처 지문 '+ref.sourceSha256);
    }
    view.rows.forEach((row,i) => {
      if (i === index) row.requests = {title:'사건 구간의 관측 요청 '+count+'건',lines};
      else row.lines.push('이 배포의 요청은 조회하지 않았습니다.');
    });
  }

  function componentImpact(page, result) {
    requireFlow(result.origin === 'synthetic');
    if (result.status === 'partial') {
      fields(result,'origin reason status');
      const reasons = new Map([['impact_gap','부분 수집'],['impact_limit','표시 한도 초과'],
        ['missing_manifest','명세 누락'],['missing_asset','자산 누락'],['late_manifest','조사 이후 명세 수집'],
        ['late_asset','조사 이후 자산 수집'],['late_link','조사 이후 연결 수집']]);
      requireFlow(reasons.has(result.reason));
      return {title:'배포 후보 미확인 · '+reasons.get(result.reason),rows:[]};
    }
    fields(result,'causation count execution knownAt origin propagation references selectedComponent selectedEvent status validAt');
    const {references,count,selectedComponent} = result;
    requireFlow(page.status === 'complete' && result.knownAt === page.knownAt &&
      result.validAt === page.request.occurredAt && canonical(result.selectedEvent) === canonical(page.selectedEvent) &&
      page.components.some(c => canonical(c) === canonical(selectedComponent)) &&
      ['execution','propagation','causation'].every(k => result[k] === 'unknown') &&
      Array.isArray(references) && references.length === count && count <= 50 &&
      result.status === (count ? 'complete' : 'empty'));
    const seen = new Set();
    const rows = references.map((ref,i) => {
      requireFlow(ref.serviceSha256 !== page.row.serviceSha256 || ref.deploymentSha256 !== page.row.deploymentSha256);
      const shared = ref.assetSha256 === page.selectedAsset.assetSha256;
      return {title:'배포 후보 '+(i+1)+(shared ? ' · 공유 자산' : ' · 다른 자산'),
        lines:deploymentLines(ref,result.knownAt,seen)};
    });
    return {title:'같은 버전의 배포 후보 근거 '+count+'건 · 합성 자료',rows,
      lines:['선택한 이름 지문 '+selectedComponent.nameSha256,'선택한 버전 지문 '+selectedComponent.versionSha256,
        '기준 시각 '+result.validAt+' · 조사 시각 '+result.knownAt+' · 실제 실행과 장애 전파는 미확인입니다.']};
  }

  function buildTimeline(page, history, group, requests, assignments, assets) {
    requireFlow(history.origin === 'synthetic');
    if (history.status === 'partial') {
      fields(history,'origin reason status');
      requireFlow(['gap','invalid_interval','incomplete_link','history_limit','query_limit'].includes(history.reason));
      group.lines.push('빌드 이력이 일부만 수집되거나 조회되어 교체 여부를 확인할 수 없습니다.');
      return;
    }
    const {evidence:items,observedBuilds,status:pointStatus,reason:pointReason,...pins} = page;
    const {start,end,evidence,segments,status,reason,observation,...context} = history;
    const index = items.findIndex(item => canonical(item) === canonical(observation));
    requireFlow(index >= 0 && observation.kind === 'observed' && canonical(context) === canonical(pins) &&
      Number.isSafeInteger(start) && Number.isSafeInteger(end) && start < end &&
      Array.isArray(evidence) && evidence.length <= 50 && Array.isArray(segments));
    const bounds = new Set([start,end]);
    for (const item of evidence) {
      fields(item,'buildSha256 collectedAt kind sourceSha256 validFrom validUntil');
      const {validFrom,validUntil,collectedAt,kind} = item;
      requireFlow([validFrom,validUntil,collectedAt].every(Number.isSafeInteger) &&
        start <= validFrom && validFrom < validUntil && validUntil <= end && collectedAt <= pins.knownAt &&
        ['observed','declared'].includes(kind) && digestValid(item.buildSha256) && digestValid(item.sourceSha256));
      bounds.add(validFrom);
      bounds.add(validUntil);
    }
    const {workloadSha256,...selected} = observation;
    selected.validFrom = Math.max(start,selected.validFrom);
    selected.validUntil = Math.min(end,selected.validUntil);
    if (selected.validFrom < selected.validUntil)
      requireFlow(evidence.some(item => canonical(item) === canonical(selected)));
    const times = [...bounds].sort((a,b) => a-b);
    requireFlow(segments.length === times.length-1);
    const confirmed = evidence.some(item => item.kind === 'observed');
    requireFlow(status === (confirmed ? 'match' : 'unknown') &&
      reason === (confirmed ? null : evidence.length ? 'declaration_only' : 'no_link'));
    const labels = {observed:'빌드 관측',replacement:'빌드 교체',overlap:'여러 빌드 동시 관측',
      declaration_only:'선언만 있음',unobserved:'미관측'};
    let previous = [];
    const at = pins.request.occurredAt;
    const build = group.builds[index];
    build.caption += ' · 빌드 이력 '+segments.length+'구간';
    build.lines.push('요청 시각 '+at+' · 구간은 시작 시각을 포함하고 끝 시각은 제외합니다. 미관측은 중단을 뜻하지 않습니다.');
    build.segments = segments.map((segment,i) => {
      const left = times[i], right = times[i+1];
      const active = evidence.filter(x => x.validFrom <= left && left < x.validUntil);
      const observed = [...new Set(active.filter(x => x.kind === 'observed').map(x => x.buildSha256))].sort();
      const state = !observed.length ? (active.length ? 'declaration_only' : 'unobserved') :
        observed.length > 1 ? 'overlap' : previous.length === 1 && previous[0] !== observed[0] ? 'replacement' : 'observed';
      requireFlow(canonical(segment) === canonical({start:left,end:right,state,observedBuilds:observed}));
      previous = observed;
      const when = right <= at ? '요청 전' : left > at ? '요청 후' : '요청 시점';
      const details = requests ? segmentRequests(history,segment,requests[i]) : [];
      if (assignments && requests[i]?.count) details.push(...requestTeams(requests[i],assignments[i]));
      if (assets && requests[i]?.count)
        details.push(...segmentAssets(requests[i],assignments[i],assets[i],assets.shared));
      const contact = assets?.contacts?.[i];
      const comparison = contact && assetContacts(assets[i],assignments[i],contact);
      if (assets?.events && contact) {
        comparison.events = assetEvents(contact,assets.events[i]);
        if (assets.components) comparison.events.components = assets.components[i];
      }
      return {details,comparison,caption:when+' · '+left+' ~ '+right+' · '+labels[state],
        lines:active.length ? active.map(x => (x.kind === 'observed' ? '관측' : '선언')+' 빌드 지문 '+x.buildSha256+
          ' · 출처 지문 '+x.sourceSha256+' · 수집 시각 '+x.collectedAt) : ['이 구간에는 관측 근거가 없습니다.']};
    });
  }

  function peerAssetNeighbors(evidence, showMatrix, showTeams, showBuilds, showHistory, showRequests, showAssignments, showAssets, showContacts, showAssetEvents, showComponents, showImpact, showImpactRequests, showSegments, showMethods, showCallers, showSites, showChanges, showDeployments, showReplacement, showOutcomes, downstream, showOwners, roleView) {
    const {assets,parallel} = evidence;
    const group = showMatrix ? evidence.neighbors : parallel.pm_core_peer_asset_neighbors;
    fields(group,'access actual empty gap synthetic');
    requireFlow(canonical(group.actual) === canonical(assets.actual) &&
      canonical(group.access) === canonical(assets.access));
    const view = peerRequestAssets({...evidence,parallel:{pm_core_peer_request_assets:assets}});
    const row = group.synthetic;
    requireFlow(row.origin === 'synthetic');
    if (row.status === 'restricted')
      return {recorded:view.recorded,lines:['조회 권한이 제한되어 자산과 배포를 확인할 수 없습니다.']};
    const entries = view.incident?.events.find(event => event.workload)?.workload.comparison?.requests;
    if (!entries || assets.synthetic.status !== 'complete') return view;
    const page = assets.synthetic;
    const entry = entries[evidence.requests.synthetic.references.findIndex(
      ref => canonical(ref) === canonical(page.request))];
    if (row.status === 'partial') {
      fields(row,'origin reason status');
      requireFlow(['gap','candidate_limit'].includes(row.reason));
      entry.lines.push(row.reason === 'gap' ? '수집 공백으로 공유 배포 수를 확인할 수 없습니다.' :
        '공유 근거가 50건을 넘어 배포 수를 확인할 수 없습니다.');
      return view;
    }
    fields(row,'asset buildSha256 candidate candidates count incident knownAt origin propagation request status usage');
    const index = page.references.findIndex(ref => canonical(ref) === canonical(row.asset));
    requireFlow(index >= 0 && row.status === 'complete' && row.usage === 'unknown' &&
      row.propagation === 'unknown' && Array.isArray(row.candidates) &&
      row.count === row.candidates.length && row.count <= 50 &&
      ['request','buildSha256','candidate','incident','knownAt'].every(k => canonical(row[k]) === canonical(page[k])));
    validateCandidates(row.candidates);
    requireFlow(row.candidates.every(item => item.serviceSha256 !== page.candidate.serviceSha256 ||
      item.deploymentSha256 !== page.candidate.deploymentSha256));
    let groups = [];
    if (showMatrix) {
      const bundle = showTeams ? evidence.matrix : parallel.pm_core_peer_asset_source_matrix;
      fields(bundle,'access actual gap synthetic');
      const result = bundle.synthetic;
      requireFlow(canonical(bundle.actual) === canonical(group.actual) &&
        canonical(bundle.access) === canonical(group.access) && result.origin === 'synthetic');
      if (result.status === 'restricted')
        return {recorded:view.recorded,lines:['조회 권한이 제한되어 자산과 배포를 확인할 수 없습니다.']};
      if (result.status === 'partial') {
        fields(result,'origin reason status');
        requireFlow(['gap','claim_limit','overlap_limit','matrix_limit','candidate_limit'].includes(result.reason));
        entry.lines.push(result.reason === 'gap' ? '수집 공백으로 공유 배포의 구간을 확인할 수 없습니다.' :
          '근거가 50건을 넘어 구간을 표시할 수 없습니다. 조사 범위를 좁혀 주세요.');
        return view;
      }
      groups = matrixGroups(row,result);
      if (showTeams) {
        const teams = showBuilds ? evidence.teams : parallel.pm_core_peer_asset_matrix_owners;
        fields(teams,'access actual conflict missing synthetic');
        requireFlow(canonical(teams.actual) === canonical(group.actual) &&
          canonical(teams.access) === canonical(group.access));
        if (teams.synthetic.status === 'restricted')
          return {recorded:view.recorded,lines:['조회 권한이 제한되어 배포 담당을 확인할 수 없습니다.']};
        const notice = deploymentTeams(result,groups,teams.synthetic);
        entry.lines.push('실측 자료에는 배포 담당을 확인할 범위가 없습니다.');
        if (notice) entry.lines.push(notice);
        if (showBuilds) {
          const builds = showHistory ? evidence.builds : parallel.pm_core_peer_matrix_execution_builds;
          fields(builds,'access actual declared gap synthetic');
          requireFlow(canonical(builds.actual) === canonical(group.actual) &&
            canonical(builds.access) === canonical(group.access));
          if (builds.synthetic.status === 'restricted')
            return {recorded:view.recorded,lines:['조회 권한이 제한되어 실행 빌드를 확인할 수 없습니다.']};
          entry.lines.push('실측 자료에는 공유 배포의 실행 빌드를 확인할 범위가 없습니다.');
          if (!notice) executionBuilds(result,groups,teams.synthetic,builds.synthetic);
          if (showHistory && !notice) {
            const history = showRequests ? evidence.history : parallel.pm_core_peer_workload_build_history;
            fields(history,'access actual gap overlap synthetic');
            requireFlow(canonical(history.actual) === canonical(group.actual) &&
              canonical(history.access) === canonical(group.access));
            if (history.synthetic.status === 'restricted')
              return {recorded:view.recorded,lines:['조회 권한이 제한되어 빌드 이력을 확인할 수 없습니다.']};
            entry.lines.push('실측 자료에는 워크로드의 빌드 이력을 확인할 범위가 없습니다.');
            const i = result.rows.findIndex(row => canonical(row) === canonical(teams.synthetic.row));
            if (!showRequests || history.synthetic.status === 'partial') {
              buildTimeline(builds.synthetic,history.synthetic,groups[i]);
            } else {
              const queries = showAssignments ? evidence.segmentRequests : parallel.pm_core_peer_segment_requests;
              fields(queries,'access actual before empty gap overlap synthetic');
              requireFlow(canonical(queries.actual) === canonical(group.actual) &&
                canonical(queries.access) === canonical(group.access));
              const {before,synthetic,overlap} = queries;
              if ([before,synthetic,overlap,history.overlap].some(x => x.status === 'restricted'))
                return {recorded:view.recorded,lines:['조회 권한이 제한되어 구간 요청을 확인할 수 없습니다.']};
              entry.lines.push('실측 자료에는 구간 요청을 확인할 범위가 없습니다.');
              const main = history.synthetic;
              const at = main.request.occurredAt;
              const current = main.segments.findIndex(s => s.start <= at && at < s.end);
              requireFlow(current > 0 && main.segments[current].observedBuilds.length &&
                main.segments[current-1].observedBuilds.length);
              let assignments, links;
              if (showAssignments) {
                const roster = showAssets ? evidence.requestTeams : parallel.pm_core_peer_segment_request_teams;
                fields(roster,'access actual before conflict gap missing synthetic');
                requireFlow(canonical(roster.actual) === canonical(group.actual) &&
                  canonical(roster.access) === canonical(group.access));
                if ([roster.before,roster.synthetic].some(x => x.status === 'restricted'))
                  return {recorded:view.recorded,lines:['조회 권한이 제한되어 요청별 배포 담당을 확인할 수 없습니다.']};
                entry.lines.push('실측 자료에는 요청별 배포 담당을 확인할 범위가 없습니다.');
                assignments = {[current-1]:roster.before,[current]:roster.synthetic};
              }
              if (showAssets) {
                const catalog = showContacts ? evidence.requestAssets : parallel.pm_core_peer_segment_request_assets;
                fields(catalog,'access actual before conflict empty gap retained synthetic');
                requireFlow(canonical(catalog.actual) === canonical(group.actual) &&
                  canonical(catalog.access) === canonical(group.access));
                if ([catalog.before,catalog.synthetic].some(x => x.status === 'restricted'))
                  return {recorded:view.recorded,lines:['조회 권한이 제한되어 요청별 자산을 확인할 수 없습니다.']};
                entry.lines.push('실측 자료에는 요청별 자산을 확인할 범위가 없습니다.');
                links = {shared:result.asset.assetSha256,[current-1]:catalog.before,[current]:catalog.synthetic};
                if (showContacts) {
                  const contacts = showAssetEvents ? evidence.assetContacts : parallel.pm_core_peer_segment_asset_contacts;
                  fields(contacts,'access actual before conflict gap late missing synthetic');
                  requireFlow(canonical(contacts.actual) === canonical(group.actual) &&
                    canonical(contacts.access) === canonical(group.access));
                  if ([contacts.before,contacts.synthetic].some(x => x.status === 'restricted'))
                    return {recorded:view.recorded,lines:['조회 권한이 제한되어 자산 소유 신고를 비교할 수 없습니다.']};
                  entry.lines.push('실측 자료에는 자산 소유 신고를 비교할 범위가 없습니다.');
                  links.contacts = {[current-1]:contacts.before,[current]:contacts.synthetic};
                  if (showAssetEvents) {
                    const events = showComponents ? evidence.assetEvents : parallel.pm_core_peer_segment_asset_events;
                    fields(events,'access actual before empty gap generation late synthetic');
                    requireFlow(canonical(events.actual) === canonical(group.actual) &&
                      canonical(events.access) === canonical(group.access));
                    if ([events.before,events.synthetic].some(x => x.status === 'restricted'))
                      return {recorded:view.recorded,lines:['조회 권한이 제한되어 자산 사건을 표시할 수 없습니다.']};
                    entry.lines.push('실측 자료에는 자산 사건을 확인할 범위가 없습니다.');
                    links.events = {[current-1]:events.before,[current]:events.synthetic};
                    if (showComponents) {
                      const inventory = showImpact ? evidence.assetComponents : parallel.pm_core_peer_segment_asset_components;
                      fields(inventory,'access actual before empty gap late mismatch missing other synthetic');
                      requireFlow(canonical(inventory.actual) === canonical(group.actual) &&
                        canonical(inventory.access) === canonical(group.access));
                      const pages = [inventory.before,inventory.synthetic];
                      if (pages.some(x => x.status === 'restricted'))
                        return {recorded:view.recorded,lines:['조회 권한이 제한되어 구성요소를 비교할 수 없습니다.']};
                      const pair = componentViews([events.before,events.synthetic],pages);
                      if (showImpact) {
                        const impact = showImpactRequests ? evidence.componentImpact : parallel.pm_core_component_deployment_impact;
                        fields(impact,'actual empty gap generation late mismatch missing restricted synthetic');
                        requireFlow(canonical(impact.actual) === canonical(group.actual));
                        if (impact.synthetic.status === 'restricted')
                          return {recorded:view.recorded,lines:['조회 권한이 제한되어 배포 후보를 표시할 수 없습니다.']};
                        pair[1].impact = componentImpact(pages[1],impact.synthetic);
                        if (showImpactRequests) {
                          const calls = showSegments ? evidence.componentImpactRequests : parallel.pm_core_component_impact_requests;
                          fields(calls,'actual empty gap late mismatch missing restricted synthetic');
                          requireFlow(canonical(calls.actual) === canonical(group.actual));
                          if (calls.synthetic.status === 'restricted')
                            return {recorded:view.recorded,lines:['조회 권한이 제한되어 배포별 요청을 표시할 수 없습니다.']};
                          impactRequests(impact.synthetic,pair[1].impact,calls.synthetic);
                          if (showSegments) {
                            const spans = showMethods ? evidence.componentRequestSegments : parallel.pm_core_component_request_segments;
                            fields(spans,'actual empty late mismatch missing partial restricted synthetic');
                            requireFlow(canonical(spans.actual) === canonical(group.actual));
                            if (spans.synthetic.status === 'restricted')
                              return {recorded:view.recorded,lines:['조회 권한이 제한되어 관측 구간을 표시할 수 없습니다.']};
                            let methodDetail;
                            if (showMethods) {
                              const methods = showCallers ? evidence.componentSegmentMethods : parallel.pm_core_component_segment_methods;
                              fields(methods,'actual conflict empty gap mismatch missing restricted synthetic unmapped');
                              requireFlow(canonical(methods.actual) === canonical(group.actual));
                              if (methods.synthetic.status === 'restricted')
                                return {recorded:view.recorded,lines:['조회 권한이 제한되어 관측 메서드를 표시할 수 없습니다.']};
                              methodDetail = segmentMethods(spans.synthetic,methods.synthetic);
                              if (showCallers) {
                                const callers = showSites ? evidence.componentMethodCallers : parallel.pm_core_component_method_callers;
                                fields(callers,'actual empty gap mismatch missing restricted synthetic');
                                requireFlow(canonical(callers.actual) === canonical(group.actual));
                                if (callers.synthetic.status === 'restricted')
                                  return {recorded:view.recorded,lines:['조회 권한이 제한되어 직접 호출자를 표시할 수 없습니다.']};
                                methodDetail.callers = methodCallers(methods.synthetic,callers.synthetic);
                                if (showSites) {
                                  const sites = showChanges ? evidence.componentCallerSites : parallel.pm_core_component_caller_sites;
                                  fields(sites,'actual empty gap late mismatch missing restricted synthetic');
                                  requireFlow(canonical(sites.actual) === canonical(group.actual));
                                  if (sites.synthetic.status === 'restricted')
                                    return {recorded:view.recorded,lines:['조회 권한이 제한되어 호출 지점을 표시할 수 없습니다.']};
                                  const detail = callerSites(callers.synthetic,sites.synthetic);
                                  if (showChanges && detail.lines.length) {
                                    const changes = showDeployments ? evidence.componentSiteChanges : parallel.pm_core_component_site_changes;
                                    fields(changes,'actual empty gap late mismatch missing restricted synthetic');
                                    requireFlow(canonical(changes.actual) === canonical(group.actual));
                                    if (changes.synthetic.status === 'restricted')
                                      return {recorded:view.recorded,lines:['조회 권한이 제한되어 변경을 표시할 수 없습니다.']};
                                    detail.changes = siteChanges(sites.synthetic,changes.synthetic);
                                    if (showDeployments && changes.synthetic.status === 'complete') {
                                      const pairs = showReplacement ? evidence.componentChangeDeployments : parallel.pm_core_component_change_deployments;
                                      fields(pairs,'actual empty gap late mismatch missing restricted synthetic');
                                      requireFlow(canonical(pairs.actual) === canonical(group.actual));
                                      if (pairs.synthetic.status === 'restricted')
                                        return {recorded:view.recorded,lines:['조회 권한이 제한되어 배포 비교를 표시할 수 없습니다.']};
                                      detail.changes.pairs = changeDeployments(changes.synthetic,pairs.synthetic);
                                      if (showReplacement && pairs.synthetic.status === 'complete') {
                                        const next = showOutcomes ? evidence.componentChangeReplacement : parallel.pm_core_component_change_replacement;
                                        fields(next,'actual conflict empty excluded gap late mismatch missing restricted synthetic');
                                        requireFlow(canonical(next.actual) === canonical(pairs.actual));
                                        if (next.synthetic.status === 'restricted')
                                          return {recorded:view.recorded,lines:['조회 권한이 제한되어 후속 배포를 표시할 수 없습니다.']};
                                        detail.changes.pairs.next = changeReplacement(pairs.synthetic,next.synthetic);
                                        if (showOutcomes && next.synthetic.status === 'complete') {
                                          const results = downstream ? evidence.componentChangeRequestOutcomes : parallel.pm_core_change_request_outcomes;
                                          fields(results,'actual conflict duplicate empty gap late mismatch restricted synthetic');
                                          requireFlow(canonical(results.actual) === canonical(next.actual));
                                          if (results.synthetic.status === 'restricted')
                                            return {recorded:view.recorded,lines:['조회 권한이 제한되어 요청 결과를 표시할 수 없습니다.']};
                                          const outcomes = changeOutcomes(next.synthetic,results.synthetic);
                                          if (downstream && outcomes.lines.length) {
                                            const compareIntervals = downstream === 'eventIntervals' || ['intervalRequests','retryLineage','executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream);
                                            const compareEvents = compareIntervals || downstream === 'eventRecurrence';
                                            const compareOwners = compareEvents || downstream === 'ownerChange';
                                            const compareSuccessorTeams = compareOwners || downstream === 'successorHandoff';
                                            const ownerView = compareSuccessorTeams || downstream === 'successorOwners' || downstream === 'successorTeams';
                                            const savedConsumers = ownerView || downstream === 'savedConsumers' || downstream === 'successor';
                                            const savedEvents = savedConsumers || downstream === 'savedEvents';
                                            const savedSpans = savedEvents || downstream === 'savedSpans';
                                            const savedRequests = savedSpans || downstream === 'savedRequests';
                                            const savedCut = downstream === 'savedCut' || downstream === 'savedContacts' || downstream === 'savedSiblings' || savedRequests;
                                            const commonView = downstream === 'common' || downstream === 'savedCommon' || savedCut;
                                            const bypassView = commonView || downstream === 'bypass' || downstream === 'savedBypass';
                                            const edgeView = bypassView || downstream === 'edges';
                                            const rootView = edgeView || downstream === 'roots';
                                            const pathView = rootView || downstream === 'paths';
                                            const inventoryView = pathView || downstream === 'inventory';
                                            const dependencies = inventoryView || downstream === 'dependencies';
                                            const recurrence = dependencies || downstream === 'recurrence';
                                            const destinations = recurrence || downstream === 'destinations';
                                            const handoff = destinations || downstream === 'handoff';
                                            const showEvents = handoff || downstream === 'failureEvents';
                                            const peerResults = showEvents || downstream === 'peerResults';
                                            const shared = peerResults || downstream === 'shared';
                                            const contacts = shared ? evidence.componentDownstreamContacts : parallel.pm_core_downstream_contacts;
                                            const calls = shared || downstream === 'contacts' ? evidence.componentChangeFailureDownstream : parallel.pm_core_change_failure_downstream;
                                            fields(calls,'actual build conflict empty gap late mismatch otherSource restricted synthetic');
                                            requireFlow(canonical(calls.actual) === canonical(results.actual));
                                            if (calls.synthetic.status === 'restricted')
                                              return {recorded:view.recorded,lines:['조회 권한이 제한되어 하위 호출을 표시할 수 없습니다.']};
                                            outcomes.calls = failureCalls(results.synthetic,calls.synthetic);
                                            if ((shared || downstream === 'contacts') && calls.synthetic.status === 'complete') {
                                              fields(contacts,'actual build conflict empty gap late mismatch ownerOnly restricted synthetic');
                                              requireFlow(canonical(contacts.actual) === canonical(calls.actual));
                                              if (contacts.synthetic.status === 'restricted')
                                                return {recorded:view.recorded,lines:['조회 권한이 제한되어 담당 근거를 표시할 수 없습니다.']};
                                              outcomes.calls.contacts = downstreamContacts(calls.synthetic,contacts.synthetic);
                                              if (shared) {
                                                const users = peerResults ? evidence.componentDownstreamSharedUsers : parallel.pm_core_downstream_shared_users;
                                                fields(users,'actual conflict empty gap late mismatch missing restricted synthetic');
                                                requireFlow(canonical(users.actual) === canonical(contacts.actual));
                                                if (users.synthetic.status === 'restricted')
                                                  return {recorded:view.recorded,lines:['조회 권한이 제한되어 공유 배포를 표시할 수 없습니다.']};
                                                outcomes.calls.shared = sharedUsers(contacts.synthetic,users.synthetic);
                                                if (peerResults) {
                                                  const group = showEvents ? evidence.componentSharedUserOutcomes : parallel.pm_core_shared_user_outcomes;
                                                  fields(group,'actual conflict empty gap late mismatch restricted synthetic');
                                                  requireFlow(canonical(group.actual) === canonical(users.actual));
                                                  if (group.synthetic.status === 'restricted')
                                                    return {recorded:view.recorded,lines:['조회 권한이 제한되어 공유 배포의 요청을 표시할 수 없습니다.']};
                                                  outcomes.calls.peer = peerOutcomes(users.synthetic,group.synthetic);
                                                  if (showEvents && group.synthetic.status === 'complete') {
                                                    const events = handoff ? evidence.componentSharedFailureEvents : parallel.pm_core_shared_failure_events;
                                                    fields(events,'actual conflict empty gap late mismatch restricted synthetic');
                                                    requireFlow(canonical(events.actual) === canonical(group.actual));
                                                    if (events.synthetic.status === 'restricted')
                                                      return {recorded:view.recorded,lines:['조회 권한이 제한되어 보안 사건을 표시할 수 없습니다.']};
                                                    outcomes.calls.peer.events = sharedFailureEvents(group.synthetic,events.synthetic);
                                                    if (handoff) {
                                                      const owners = destinations ? evidence.componentSharedEventOwnerChange : parallel.pm_core_shared_event_owner_change;
                                                      fields(owners,'actual conflict gap late mismatch missing restricted synthetic unchanged');
                                                      requireFlow(canonical(owners.actual) === canonical(events.actual));
                                                      if (owners.synthetic.status === 'restricted')
                                                        return {recorded:view.recorded,lines:['조회 권한이 제한되어 자산 담당 팀을 표시할 수 없습니다.'],siteNotice:'자산 담당 팀 조회 권한이 제한되었습니다.'};
                                                      if (destinations && events.synthetic.status === 'complete') {
                                                        const history = recurrence ? evidence.componentSharedEventServiceHandoff : parallel.pm_core_shared_event_service_handoff;
                                                        const follow = dependencies ? evidence.componentSharedServiceRecurrence : recurrence && parallel.pm_core_shared_service_recurrence;
                                                        const delta = inventoryView ? evidence.componentRecurrenceDependencyChange : dependencies && parallel.pm_core_recurrence_dependency_change;
                                                        const common = commonView ? (downstream === 'common' ?
                                                          parallel.pm_core_dependency_common_edges : evidence.componentDependencyCommonEdges) : undefined;
                                                        if (commonView) {
                                                          requireFlow(common.synthetic && canonical(common.actual) === canonical(events.actual));
                                                          if (common.synthetic.status === 'restricted')
                                                            return {recorded:view.recorded,lines:['공통 연결 조회 권한이 제한되었습니다.'],siteNotice:'공통 연결 조회 권한이 제한되었습니다.'};
                                                        }
                                                        let cutView;
                                                        if (downstream === 'savedCommon' || savedCut) {
                                                          const cuts = savedCut ? evidence.componentDependencyCutAssets : parallel.pm_core_dependency_cut_assets;
                                                          requireFlow(canonical(cuts.actual) === canonical(events.actual));
                                                          cutView = {inputs:evidence.dependencyCommonEdgesView.convergingInputs,
                                                            source:common.converging,result:cuts.converging};
                                                          if (savedCut) {
                                                            const group = downstream === 'savedCut' ? parallel.pm_core_dependency_cut_contacts : evidence.componentDependencyCutContacts;
                                                            requireFlow(group.converging && canonical(group.actual) === canonical(cuts.actual));
                                                            cutView.contacts = group.converging;
                                                            if (downstream !== 'savedCut' && group.converging.status === 'complete') {
                                                              const peers = downstream === 'savedContacts' ? parallel.pm_core_dependency_cut_sibling_deployments : evidence.componentDependencyCutSiblings;
                                                              requireFlow(peers.converging && canonical(peers.actual) === canonical(cuts.actual));
                                                              cutView.siblings = peers.converging;
                                                              if (downstream === 'savedSiblings' || savedRequests) {
                                                                const requests = savedRequests ? evidence.componentDependencyCutSiblingRequests : parallel.pm_core_dependency_cut_sibling_requests;
                                                                requireFlow(requests.converging && canonical(requests.actual) === canonical(cuts.actual));
                                                                cutView.requests = requests.converging;
                                                                if (savedRequests) {
                                                                  const spans = savedSpans ? evidence.componentDependencyCutSiblingRequestSpans : parallel.pm_core_cut_sibling_request_spans;
                                                                  requireFlow(spans.converging && canonical(spans.actual) === canonical(cuts.actual));
                                                                  cutView.spans = spans.converging;
                                                                  if (savedSpans) {
                                                                    const events = savedEvents ? evidence.componentDependencyCutSiblingSpanEvents : parallel.pm_core_cut_sibling_span_events;
                                                                    requireFlow(events.converging && canonical(events.actual) === canonical(cuts.actual));
                                                                    cutView.events = events.converging;
                                                                    if (savedEvents) {
                                                                      const group = savedConsumers ? evidence.componentDependencyCutSpanEventConsumers : parallel.pm_core_cut_span_event_consumers;
                                                                      requireFlow(group.converging && canonical(group.actual) === canonical(cuts.actual));
                                                                      cutView.consumers = group.converging;
                                                                      if (savedConsumers) {
                                                                        const successor = ownerView || downstream === 'successor';
                                                                        const follow = ownerView ? evidence.componentDependencyCutConsumerSuccessor : successor ? parallel.pm_core_cut_consumer_successor : parallel.pm_core_cut_consumer_recovery;
                                                                        requireFlow(follow.converging && canonical(follow.actual) === canonical(group.actual));
                                                                        cutView.consumers = {...group.converging,[successor ? "successorPage" : "recoveryPage"]:follow.converging};
                                                                        if (ownerView) {
                                                                          const teams = compareSuccessorTeams || downstream === 'successorTeams';
                                                                          const claims = teams ? evidence.componentDependencyCutSuccessorOwners : parallel.pm_core_cut_successor_owners;
                                                                          if (teams) {
                                                                            const record = compareSuccessorTeams ? evidence.componentDependencyCutSuccessorTeams : parallel.pm_core_cut_successor_teams;
                                                                            requireFlow(record.converging && canonical(record.actual) === canonical(group.actual));
                                                                            cutView.consumers.teamPage = record.converging;
                                                                            if (compareSuccessorTeams) {
                                                                              const comparison = compareOwners ? evidence.componentDependencyCutSuccessorHandoff : parallel.pm_core_cut_successor_handoff;
                                                                              if (compareOwners) {
                                                                                const change = compareEvents ? evidence.componentDependencyCutSuccessorOwnerChange : parallel.pm_core_cut_successor_owner_change;
                                                                                if (compareEvents) {
                                                                                  const events = compareIntervals ? evidence.componentDependencyCutSuccessorEventRecurrence : parallel.pm_core_cut_successor_event_recurrence;
                                                                                  if (compareIntervals) {
                                                                                    const showRequests = ['intervalRequests','retryLineage','executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream);
                                                                                    const segments = showRequests ? evidence.componentDependencyCutSuccessorEventIntervals : parallel.pm_core_cut_successor_event_intervals;
                                                                                    if (showRequests) {
                                                                                      const outcomes = ['retryLineage','executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream) ? evidence.componentDependencyCutIntervalRequestOutcomes : parallel.pm_core_cut_interval_request_outcomes;
                                                                                      if (['retryLineage','executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream)) {
                                                                                        const links = ['executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream) ? evidence.componentDependencyCutIntervalRetryLineage : parallel.pm_core_cut_interval_retry_lineage;
                                                                                        if (['executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream)) {
                                                                                          const paths = ['componentVersions','componentCalls','componentTargets'].includes(downstream) ? evidence.componentDependencyCutRetryExecutionPaths : parallel.pm_core_cut_retry_execution_paths;
                                                                                          if (['componentVersions','componentCalls','componentTargets'].includes(downstream)) {
                                                                                            const versions = ['componentCalls','componentTargets'].includes(downstream) ? evidence.componentDependencyCutRetryComponentVersions : parallel.pm_core_cut_retry_component_versions;
                                                                                            if (['componentCalls','componentTargets'].includes(downstream)) {
                                                                                              const calls = downstream === 'componentTargets' ? evidence.componentDependencyCutRetryComponentCalls : parallel.pm_core_cut_retry_component_calls;
                                                                                              requireFlow(calls.converging && canonical(calls.actual) === canonical(group.actual));
                                                                                              cutView.consumers.componentCalls = calls.converging;
                                                                                              if (downstream === 'componentTargets') {
                                                                                                const targets = showOwners ? evidence.componentDependencyCutRetryComponentTargets : parallel.pm_core_cut_retry_component_targets;
                                                                                                requireFlow(targets.converging && canonical(targets.actual) === canonical(group.actual));
                                                                                                cutView.consumers.targets = targets.converging;
                                                                                                if (showOwners) {
                                                                                                  const owners = roleView ? evidence.componentDependencyCutRetryComponentTargetOwners : parallel.pm_core_cut_retry_component_target_owners;
                                                                                                  requireFlow(owners.converging && canonical(owners.actual) === canonical(group.actual));
                                                                                                  cutView.consumers.targetOwners = owners.converging;
                                                                                                  if (roleView) Object.assign(cutView.consumers,{targetTeams:roleView.teams,transfers:roleView.transfers});
                                                                                                }
                                                                                              }
                                                                                            }
                                                                                            requireFlow(versions.converging && canonical(versions.actual) === canonical(group.actual));
                                                                                            cutView.consumers.versions = versions.converging;
                                                                                          }
                                                                                          requireFlow(paths.converging && canonical(paths.actual) === canonical(group.actual));
                                                                                          cutView.consumers.executionPaths = paths.converging;
                                                                                        }
                                                                                        requireFlow(canonical(links.actual) === canonical(group.actual));
                                                                                        cutView.consumers.retryLinks = links;
                                                                                      }
                                                                                      requireFlow(outcomes.converging && canonical(outcomes.actual) === canonical(group.actual));
                                                                                      cutView.consumers.requestOutcomes = outcomes.converging;
                                                                                    }
                                                                                    requireFlow(segments.converging && canonical(segments.actual) === canonical(group.actual));
                                                                                    cutView.consumers.intervalPage = segments.converging;
                                                                                  }
                                                                                  requireFlow(events.converging && canonical(events.actual) === canonical(group.actual));
                                                                                  cutView.consumers.recurrencePage = events.converging;
                                                                                }
                                                                                requireFlow(change.converging && canonical(change.actual) === canonical(group.actual));
                                                                                cutView.consumers.ownerChangePage = change.converging;
                                                                              }
                                                                              requireFlow(comparison.converging && canonical(comparison.actual) === canonical(group.actual));
                                                                              cutView.consumers.handoffPage = comparison.converging;
                                                                            }
                                                                          }
                                                                          requireFlow(claims.converging && canonical(claims.actual) === canonical(group.actual));
                                                                          cutView.consumers.ownerPage = claims.converging;
                                                                        }
                                                                      }
                                                                    }
                                                                  }
                                                                }
                                                              }
                                                            }
                                                          }
                                                          if ([cutView.source,cutView.result,...Object.values(cutView.inputs)].some(p => p.status === 'restricted'))
                                                            return {recorded:view.recorded,lines:['배포와 자산 조회 권한이 제한되었습니다.'],siteNotice:'배포와 자산 조회 권한이 제한되었습니다.'};
                                                        }
                                                        const impact = bypassView ? (downstream === 'bypass' ?
                                                          parallel.pm_core_dependency_edge_impact : evidence.componentDependencyEdgeImpact) : undefined;
                                                        if (bypassView) {
                                                          requireFlow(impact.synthetic && canonical(impact.actual) === canonical(events.actual));
                                                          if (impact.synthetic.status === 'restricted')
                                                            return {recorded:view.recorded,lines:['우회 경로 조회 권한이 제한되었습니다.'],siteNotice:'우회 경로 조회 권한이 제한되었습니다.'};
                                                        }
                                                        const edges = bypassView ? evidence.componentDependencyEdgeChanges : edgeView ? parallel.pm_core_dependency_edge_changes : undefined;
                                                        if (edgeView) {
                                                          requireFlow(edges.synthetic && canonical(edges.actual) === canonical(events.actual));
                                                          if (edges.synthetic.status === 'restricted')
                                                            return {recorded:view.recorded,lines:['패키지 연결 조회 권한이 제한되었습니다.'],siteNotice:'패키지 연결 조회 권한이 제한되었습니다.'};
                                                        }
                                                        const roots = edgeView ? evidence.componentDependencyRootChanges : rootView ? parallel.pm_core_dependency_root_changes : undefined;
                                                        if (rootView) {
                                                          requireFlow(roots.synthetic && canonical(roots.actual) === canonical(events.actual));
                                                          if (roots.synthetic.status === 'restricted')
                                                            return {recorded:view.recorded,lines:['직접 의존 항목 조회 권한이 제한되었습니다.'],siteNotice:'직접 의존 항목 조회 권한이 제한되었습니다.'};
                                                        }
                                                        const paths = rootView ? evidence.componentDependencyComponentPaths : pathView ? parallel.pm_core_dependency_component_paths : undefined;
                                                        if (rootView) requireFlow(paths);
                                                        if (pathView) {
                                                          requireFlow(paths.synthetic && canonical(paths.actual) === canonical(events.actual));
                                                          if (paths.synthetic.status === 'restricted')
                                                            return {recorded:view.recorded,lines:['의존 경로 조회 권한이 제한되었습니다.'],siteNotice:'의존 경로 조회 권한이 제한되었습니다.'};
                                                        }
                                                        const inventory = pathView ? evidence.componentDependencyComponentDelta : inventoryView ? parallel.pm_core_dependency_component_delta : undefined;
                                                        if (inventoryView) {
                                                          requireFlow(canonical(inventory.actual) === canonical(events.actual) && inventory.synthetic);
                                                          if (inventory.synthetic.status === 'restricted')
                                                            return {recorded:view.recorded,lines:['구성요소 조회 권한이 제한되었습니다.'],siteNotice:'구성요소 조회 권한이 제한되었습니다.'};
                                                        }
                                                        if (dependencies) {
                                                          requireFlow(canonical(delta.actual) === canonical(events.actual));
                                                          if (delta.synthetic.status === 'restricted')
                                                            return {recorded:view.recorded,lines:['하위 서비스 조회 권한이 제한되었습니다.'],siteNotice:'하위 서비스 조회 권한이 제한되었습니다.'};
                                                        }
                                                        if (recurrence) {
                                                          requireFlow(canonical(follow.actual) === canonical(events.actual));
                                                          if (follow.synthetic.status === 'restricted')
                                                            return {recorded:view.recorded,lines:['후속 요청 조회 권한이 제한되었습니다.'],siteNotice:'후속 요청 조회 권한이 제한되었습니다.'};
                                                        }
                                                        requireFlow(canonical(history.actual) === canonical(events.actual));
                                                        if (history.synthetic.status === 'restricted')
                                                          return {recorded:view.recorded,lines:['조회 권한이 제한되어 현재 배포를 표시할 수 없습니다.'],siteNotice:'현재 배포 조회 권한이 제한되었습니다.'};
                                                        sharedEventHandoff(events.synthetic,owners.synthetic);
                                                        outcomes.calls.peer.handoff = recurrence ?
                                                          serviceRecurrence(owners.synthetic,history.synthetic,follow.synthetic,delta && delta.synthetic,inventory?.synthetic,paths?.synthetic,roots?.synthetic,edges?.synthetic,impact?.synthetic,common?.synthetic,cutView) :
                                                          serviceDestinations(owners.synthetic,history.synthetic);
                                                      } else if (events.synthetic.status === 'complete')
                                                        outcomes.calls.peer.handoff = sharedEventHandoff(events.synthetic,owners.synthetic);
                                                      else view.siteNotice = outcomes.calls.peer.events.notice || '합성 보안 사건 0건을 확인했습니다. 담당 팀 비교 대상이 없습니다.';
                                                    }
                                                  }
                                                }
                                              }
                                            }
                                          }
                                          detail.changes.pairs.next.outcomes = outcomes;
                                        }
                                      }
                                    }
                                  }
                                  if (detail.lines.length) methodDetail.callers.sites = detail;
                                  else view.siteNotice = detail.title;
                                }
                                methodDetail.lines.push('실측 자료에는 직접 호출자를 확인할 범위가 없습니다.');
                              }
                            }
                            const detail = requestSegments(calls.synthetic,spans.synthetic,methodDetail);
                            if (methodDetail) {
                              detail.methods = methodDetail;
                              detail.lines.push('실측 자료에는 관측 메서드를 확인할 범위가 없습니다.');
                            }
                            pair[1].impact.rows.find(row => row.requests).requests.segments = detail;
                            pair[1].lines.push('실측 자료에는 요청 구간을 확인할 범위가 없습니다.');
                          }
                          pair[1].lines.push('실측 자료에는 배포별 요청을 확인할 범위가 없습니다.');
                        }
                        pair[1].lines.push('실측 자료에는 배포 후보를 확인할 범위가 없습니다.');
                      }
                      links.components = {[current-1]:pair[0],[current]:pair[1]};
                      entry.lines.push('실측 자료에는 구성요소를 비교할 범위가 없습니다.');
                    }
                  }
                }
              }
              buildTimeline(builds.synthetic,main,groups[i],{[current-1]:before,[current]:synthetic},assignments,links);
              // Keep the alternate synthetic history separate from the selected replacement.
              if (synthetic.status === 'complete' && before.status === 'complete') {
                const alt = history.overlap;
                const simultaneous = alt.segments.findIndex(s => s.state === 'overlap');
                requireFlow(simultaneous >= 0 &&
                  canonical(alt.observation) === canonical(main.observation));
                const comparison = {builds:builds.synthetic.evidence.map(() => ({caption:'합성 대조 · 동시 관측',lines:[]}))};
                buildTimeline(builds.synthetic,alt,comparison,{[simultaneous]:overlap},showAssignments ? {} : undefined,showAssets ? {} : undefined);
                groups[i].builds.push(comparison.builds.find(item => item.segments));
              }
            }
          }
        }
      }
    } else {
      let previous;
      for (const item of row.candidates) {
        const {serviceSha256, deploymentSha256, sourceSha256, kind} = item;
        const key = serviceSha256 + deploymentSha256;
        if (key !== previous) {
          groups.push({caption:'배포 '+(groups.length+1),lines:['서비스 지문 '+serviceSha256,'배포 지문 '+deploymentSha256]});
          previous = key;
        }
        groups.at(-1).lines.push((kind === 'observed' ? '관측' : '선언')+' · 출처 지문 '+sourceSha256);
      }
    }
    entry.neighbors = {caption:'자산 근거 '+(index+1)+' · 공유 배포 '+groups.length+'건',
      lines:['자산 지문 '+row.asset.assetSha256,'자산 출처 지문 '+row.asset.sourceSha256,
        '요청 시각의 연결 후보입니다. 실제 사용과 장애 전파는 미확인입니다.'],groups};
    return view;
  }

  function peerRequestAssets(evidence) {
    const {requests,parallel,workload} = evidence;
    const group = parallel.pm_core_peer_request_assets;
    fields(group,'access actual empty gap synthetic');
    requireFlow(canonical(group.actual) === canonical(requests.actual) &&
      canonical(group.access) === canonical(requests.access));
    const view = peerRequests({...evidence,parallel:{pm_core_peer_requests:requests}});
    const row = group.synthetic;
    requireFlow(row.origin === 'synthetic');
    if (row.status === 'restricted')
      return {recorded:view.recorded,lines:['조회 권한이 제한되어 요청과 자산을 확인할 수 없습니다.']};
    const comparison = view.incident?.events.find(event => event.workload)?.workload.comparison;
    if (!comparison?.requests) return view;
    if (row.status === 'partial') {
      fields(row,'origin reason status');
      requireFlow(['gap','reference_limit'].includes(row.reason));
      comparison.lines.push(row.reason === 'gap' ? '수집 공백으로 다른 자산의 근거 수를 확인할 수 없습니다.' :
        '자산 근거가 50건을 넘었습니다. 조사 범위를 좁혀 주세요.');
      return view;
    }
    fields(row,'buildSha256 candidate count incident knownAt origin references request sharedAssetSha256 status usage');
    const page = requests.synthetic;
    const matches = page.references.map(ref => canonical(ref) === canonical(row.request));
    requireFlow(matches.filter(Boolean).length === 1 && row.status === 'complete' && row.usage === 'unknown' &&
      row.sharedAssetSha256 === workload.synthetic.selection.assetSha256 &&
      ['buildSha256','candidate','incident','knownAt'].every(k => canonical(row[k]) === canonical(page[k])) &&
      Array.isArray(row.references) && row.count === row.references.length && row.count <= 50);
    const entry = comparison.requests[matches.indexOf(true)];
    entry.caption += ' · 다른 자산 근거 ' + row.count + '건';
    entry.lines.push('같은 배포에 연결된 자산입니다. 이 요청의 실제 사용 여부는 미확인입니다.');
    let previous = '';
    for (const ref of row.references) {
      fields(ref,'assetSha256 kind sourceSha256');
      const key = ref.assetSha256 + ref.sourceSha256 + ref.kind;
      requireFlow(digestValid(ref.assetSha256) && ref.assetSha256 !== row.sharedAssetSha256 &&
        digestValid(ref.sourceSha256) && ['declared','observed'].includes(ref.kind) && previous < key);
      previous = key;
      entry.lines.push((ref.kind === 'declared' ? '선언' : '관측') + ' · 자산 지문 ' + ref.assetSha256,
        '자산 출처 지문 ' + ref.sourceSha256);
    }
    return view;
  }

  function incidentOwners(row) {
    if (!Object.hasOwn(row,'references')) {
      if (row.status === 'restricted' || row.reason === 'gap') return incidentDetail(row,true);
      fields(row,'origin reason status');
      requireFlow(['unknown','partial'].includes(row.status) && typeof row.reason === 'string' && row.reason);
      return {lines:['담당 근거 미확인 · 사건의 출처와 조사 범위를 확인한 뒤 인계하세요.']};
    }
    const {knownAt,references,...base} = row;
    requireFlow(Number.isSafeInteger(knownAt) && knownAt >= 0 && Array.isArray(references) && references.length <= 50);
    base.references = references.map(({ownership,...ref}) => ref);
    const view = incidentDetail(base,true);
    view.incident.caption += ' · 담당 근거';
    view.incident.lines.push('인지 시각 ' + knownAt + '초 기준입니다. 담당 기록만으로 실제 책임을 확정할 수 없습니다.');
    if (view.partial) view.incident.lines.push('부분 수집 · 인계를 보류하고 빠진 요청과 사건 범위를 확인하세요.');
    references.forEach(({ownership:o,occurredAt,validity},i) => {
      requireFlow(occurredAt <= knownAt && (row.status === 'partial' || o.status === 'reported'));
      const event = view.incident.events[i];
      if (!['reported','conflict'].includes(o.status)) {
        fields(o,'reason status');
        const linked = validity.status === 'match';
        const limit = o.status === 'partial' && o.reason === 'claim_limit';
        requireFlow(linked ? limit || (o.status === 'unknown' && o.reason === 'missing_claim') :
          o.status === 'unknown' && o.reason === 'unverified_link');
        event.caption += ' · 담당 미확인';
        event.lines.push(limit ? '담당 기록이 50건을 넘습니다. 인계를 보류하고 조회 범위를 좁히세요.' :
          '인계 보류 · 자산 연결과 당시 담당 기록의 출처를 확인하세요.');
        return;
      }
      fields(o,'claims status');
      requireFlow(validity.status === 'match' && Array.isArray(o.claims) && o.claims.length && o.claims.length <= 50);
      const disputed = o.status === 'conflict';
      event.caption += disputed ? ' · 담당 충돌' : ' · 담당 기록 ' + o.claims.length + '건';
      if (disputed) event.lines.push('인계 보류 · 공유 자산의 담당 기록이 충돌합니다. 각 출처의 적용 시점을 대조하세요.');
      appendClaims(event.lines,o.claims);
    });
    return view;
  }

  function incidentComparison(row) {
    if (!Object.hasOwn(row,'references')) {
      if (row.status === 'restricted' || row.reason === 'gap') return incidentDetail(row,true);
      fields(row,'origin reason status');
      requireFlow(row.status === 'unknown' || row.status === 'partial');
      requireFlow(typeof row.reason === 'string' && row.reason.length > 0);
      return {lines:['두 조사 결과를 비교할 수 없습니다. 조사 시점과 수집 범위를 확인하세요.']};
    }
    const {previousKnownAt:first,knownAt:last,references,...base} = row;
    requireFlow(Number.isSafeInteger(first) && first >= 0 && Number.isSafeInteger(last) && first < last &&
      Array.isArray(references) && references.length <= 50);
    base.references = references.map(({change,previousValidity,...ref}) => ref);
    const view = incidentDetail(base,true);
    view.incident.caption += ' · 최초 조사와 재조사 비교';
    view.incident.lines.push('인지 시각 기준으로 비교합니다. 새로 확인한 사건도 최초 조사 전에 발생했을 수 있습니다.');
    references.forEach((ref,i) => {
      fields(ref,'change occurredAt previousValidity referenceSha256 sourceSha256 validity');
      const before = ref.previousValidity;
      const fresh = before === null;
      requireFlow(ref.occurredAt <= (fresh ? last : first));
      const same = !fresh && canonical(before) === canonical(ref.validity);
      requireFlow(ref.change === (fresh ? 'newly_known' : same ? 'unchanged' : 'changed'));
      const event = view.incident.events[i];
      event.caption += fresh ? ' · 새로 확인' : same ? ' · 판정 유지' : ' · 판정 변경';
      const current = event.lines.pop();
      const prior = fresh ? '당시에는 알려지지 않았습니다.' :
        incidentVerdict({...ref,validity:before},row.status);
      event.lines.push('최초 조사(' + first + '초) · ' + prior, '재조사(' + last + '초) · ' + current);
    });
    return view;
  }

  function incidentDetail(row, validity) {
    if (row.status === 'restricted') {
      fields(row,'origin status');
      return {lines:['조회 권한이 제한되어 사건을 확인할 수 없습니다.']};
    }
    if (row.status === 'partial' && !(validity && Array.isArray(row.references))) {
      fields(row,'origin reason status');
      requireFlow(row.reason === 'gap');
      return {lines:['수집 공백이 있어 사건 수를 확인할 수 없습니다.']};
    }
    fields(row,'collectionStatus count match origin references selection status');
    const s = row.selection;
    fields(s,'assetSha256 buildSha256 deploymentSha256 kind sourceSha256 traceSha256');
    requireFlow((row.status === 'complete' || (validity && row.status === 'partial' && row.count > 0)) && row.match === 'temporal_only' &&
      ['partial','matched'].includes(row.collectionStatus) && ['observed','declared'].includes(s.kind) &&
      [s.traceSha256,s.buildSha256,s.deploymentSha256,s.assetSha256,s.sourceSha256].every(digestValid) &&
      Array.isArray(row.references) && row.count === row.references.length && row.count <= 50);
    const seen = new Set(), events = [];
    for (const ref of row.references) {
      fields(ref,validity ? 'occurredAt referenceSha256 sourceSha256 validity' : 'referenceSha256 sourceSha256');
      const key = ref.sourceSha256 + ref.referenceSha256;
      requireFlow(digestValid(ref.referenceSha256) && digestValid(ref.sourceSha256) && !seen.has(key));
      seen.add(key);
      if (validity) {
        const verdict = incidentVerdict(ref,row.status);
        events.push({caption:'사건 ' + seen.size + ' · 발생 시각 ' + ref.occurredAt + '초(Unix 시간)',
          lines:['사건 지문 ' + ref.referenceSha256,'사건 출처 지문 ' + ref.sourceSha256,verdict]});
      } else events.push('사건 ' + seen.size + ' 지문 ' + ref.referenceSha256,'사건 출처 지문 ' + ref.sourceSha256);
    }
    return {partial:row.collectionStatus === 'partial' || row.status === 'partial',lines:['요청 지문 ' + s.traceSha256,
      '빌드 지문 ' + s.buildSha256,'배포 지문 ' + s.deploymentSha256],
      incident:{caption:(s.kind === 'observed' ? '관측' : '선언') + ' 자산 · 같은 시간대의 사건 ' + row.count + '건',
        lines:['자산 지문 ' + s.assetSha256,'자산 출처 지문 ' + s.sourceSha256,...(validity ? [] : events),
          validity ? (row.count ? '사건을 펼쳐 발생 당시의 연결을 확인하세요.' : '조회 범위 안에 대조할 사건이 없습니다.') :
            '시간만 대조했습니다. 사건 발생 당시의 자산 연결과 장애 원인은 미확인입니다.'],
        ...(validity ? {events} : {})}};
  }

  // JSON.stringify enumerates integer keys numerically, even after sorting.
  // Preserve the writer's lexical order without changing fingerprint generation.
  function sortedFlowText(value) {
    if (Array.isArray(value)) return '[' + value.map(sortedFlowText).join(',') + ']';
    if (!value || typeof value !== 'object') return JSON.stringify(value);
    return '{' + Object.keys(value).sort().map(key =>
      JSON.stringify(key) + ':' + sortedFlowText(value[key])).join(',') + '}';
  }

  function spacedFlowText(compact) {
    return compact.replace(/"(?:[^"\\]|\\.)*"|[:,]/g, token => token.length === 1 ? token+' ' : token);
  }

  // Match the recurrence producer's json.dumps(page, sort_keys=True).
  function recurrenceText(page) {
    return spacedFlowText(sortedFlowText(page)).replace(/[^\x00-\x7e]/g,
      c => '\\u' + c.charCodeAt(0).toString(16).padStart(4,'0'));
  }

  class FlowInputError extends Error {}
  class RecoverySelectionError extends FlowInputError {}

  async function readFlow(file, expected, refreshPin, environment = '') {
    if (!file.size || file.size > flowLimit)
      throw new FlowInputError('비어 있지 않은 512 KiB 이하의 근거 파일과 해당 지문을 다시 받으세요.');
    requireFlow(digestValid(expected));
    const bytes = await file.arrayBuffer();
    requireFlow(bytes.byteLength === file.size);
    if (await sha256(bytes) !== expected) throw new Error('Fingerprint mismatch');
    const text = new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(bytes);
    const doc = JSON.parse(text);
    // The join writer uses compact, sorted JSON. Reject duplicate keys and lossy numbers.
    // The timeline producer separates JSON tokens with spaces. Keep quoted text intact.
    const compact = canonical(doc);
    const showTransfers = doc.stage === 'pm_ux_cut_retry_component_target_teams_view';
    const showRoles = showTransfers || doc.stage === 'pm_ux_cut_retry_component_target_owners_view';
    let roleView;
    const showOwners = showRoles || doc.stage === 'pm_ux_cut_retry_component_targets_view';
    const downstream = showOwners || doc.stage === 'pm_ux_cut_retry_component_calls_view' ? 'componentTargets' :
      doc.stage === 'pm_ux_cut_retry_component_versions_view' ? 'componentCalls' :
      doc.stage === 'pm_ux_cut_retry_execution_paths_view' ? 'componentVersions' :
      doc.stage === 'pm_ux_cut_interval_retry_lineage_view' ? 'executionPaths' :
      doc.stage === 'pm_ux_cut_interval_request_outcomes_view' ? 'retryLineage' :
      doc.stage === 'pm_ux_cut_successor_event_intervals_view' ? 'intervalRequests' :
      doc.stage === 'pm_ux_cut_successor_event_recurrence_view' ? 'eventIntervals' :
      doc.stage === 'pm_ux_cut_successor_owner_change_view' ? 'eventRecurrence' :
      doc.stage === 'pm_ux_cut_successor_handoff_view' ? 'ownerChange' :
      doc.stage === 'pm_ux_cut_successor_teams_view' ? 'successorHandoff' :
      doc.stage === 'pm_ux_cut_successor_owners_view' ? 'successorTeams' :
      doc.stage === 'pm_ux_cut_consumer_successor_view' ? 'successorOwners' :
      doc.stage === 'pm_ux_cut_consumer_recovery_view' ? 'successor' :
      doc.stage === 'pm_ux_cut_event_consumers_view' ? 'savedConsumers' :
      doc.stage === 'pm_ux_cut_span_events_view' ? 'savedEvents' :
      doc.stage === 'pm_ux_cut_sibling_spans_view' ? 'savedSpans' :
      doc.stage === 'pm_ux_cut_sibling_requests_view' ? 'savedRequests' :
      doc.stage === 'pm_ux_dependency_cut_siblings_view' ? 'savedSiblings' :
      doc.stage === 'pm_ux_dependency_cut_contacts_view' ? 'savedContacts' :
      doc.stage === 'pm_ux_dependency_cut_assets_view' ? 'savedCut' :
      doc.stage === 'pm_ux_dependency_common_edges_view' ? 'savedCommon' :
      doc.stage === 'pm_ux_flow_restart_view' ? 'common' :
      doc.stage === 'pm_ux_dependency_bypass_view' ? 'savedBypass' :
      doc.stage === 'pm_ux_dependency_edge_view' ? 'bypass' :
      doc.stage === 'pm_ux_dependency_root_view' ? 'edges' :
      doc.stage === 'pm_ux_dependency_path_view' ? 'roots' :
      doc.stage === 'pm_ux_dependency_component_view' ? 'paths' :
      doc.stage === 'pm_ux_recurrence_dependency_view' ? 'inventory' :
      doc.stage === 'pm_ux_shared_service_recurrence_view' ? 'dependencies' :
      doc.stage === 'pm_ux_shared_service_destinations_view' ? 'recurrence' :
      doc.stage === 'pm_ux_shared_event_handoff_view' ? 'destinations' :
      doc.stage === 'pm_ux_shared_failure_events_view' ? 'handoff' :
      doc.stage === 'pm_ux_shared_user_outcomes_view' ? 'failureEvents' :
      doc.stage === 'pm_ux_downstream_shared_users_view' ? 'peerResults' :
      doc.stage === 'pm_ux_downstream_contacts_view' ? 'shared' :
      doc.stage === 'pm_ux_change_failure_downstream_view' ? 'contacts' :
      doc.stage === 'pm_ux_change_request_outcomes_view';
    const outcomeView = downstream || doc.stage === 'pm_ux_change_replacement_view';
    const replacementView = outcomeView || doc.stage === 'pm_ux_component_change_deployments_view';
    const deploymentView = replacementView || doc.stage === 'pm_ux_component_site_changes_view';
    const changeView = deploymentView || doc.stage === "pm_ux_component_caller_sites_view";
    const siteView = changeView || doc.stage === 'pm_ux_component_method_callers_view';
    const callerView = siteView || doc.stage === 'pm_ux_component_segment_methods_view';
    const methodView = callerView || doc.stage === 'pm_ux_component_request_segments_view';
    const requestSegmentView = methodView || doc.stage === 'pm_ux_component_impact_requests_view';
    const impactRequestView = requestSegmentView || doc.stage === 'pm_ux_component_impact_view';
    const impactView = impactRequestView || doc.stage === 'pm_ux_peer_segment_asset_components_view';
    const componentView = impactView || doc.stage === 'pm_ux_peer_segment_asset_events_view';
    const eventView = componentView || doc.stage === 'pm_ux_peer_segment_asset_contacts_view';
    const contactView = eventView || doc.stage === 'pm_ux_peer_segment_request_assets_view';
    const assetView = contactView || doc.stage === 'pm_ux_peer_segment_request_teams_view';
    const assignmentView = assetView || doc.stage === 'pm_ux_peer_segment_requests_view';
    const segmentView = assignmentView || doc.stage === 'pm_ux_peer_build_timeline';
    const timeline = segmentView || doc.stage === 'pm_ux_peer_execution_builds_view';
    const builds = timeline || doc.stage === 'pm_ux_peer_deployment_teams_view';
    const teams = builds || doc.stage === 'pm_ux_peer_asset_matrix_view';
    const matrix = teams || doc.stage === 'pm_ux_open_recovery';
    const neighbors = matrix || doc.stage === 'pm_ux_peer_request_assets_view';
    const requestAssets = neighbors || doc.stage === 'pm_ux_peer_requests_view';
    const requests = requestAssets || doc.stage === 'pm_ux_peer_owners_view';
    const peerClaims = requests || doc.stage === 'pm_ux_peer_events_view';
    const events = peerClaims || doc.stage === 'pm_ux_peer_workload_view';
    const workload = events || doc.stage === 'pm_ux_incident_peer_view';
    const peers = workload || doc.stage === 'pm_ux_incident_owner_view';
    const owners = doc.stage === 'pm_ux_incident_delta_view';
    const delta = doc.stage === 'pm_ux_incident_validity_view';
    const validity = doc.stage === 'pm_ux_asset_incident_view';
    const incidents = doc.stage === 'pm_ux_asset_drilldown';
    const drilldown = peers || owners || delta || validity || incidents || doc.stage === 'pm_ux_first_evidence';
    fields(doc,'evidence previous schema stage');
    requireFlow(typeof doc.stage === 'string' && doc.stage && typeof doc.schema === 'string' &&
      digestValid(doc.previous) && doc.evidence && typeof doc.evidence === 'object' && !Array.isArray(doc.evidence));
    const history = doc.stage === 'improve';
    const comparison = ['incident_brief','event_timeline','asset_impact'].includes(doc.stage);
    if (doc.schema !== 'jjamtong.flow.v1' || !(drilldown || comparison || history ||
        ['join','pm_counterexample_readiness'].includes(doc.stage)))
      throw new FlowInputError('지문은 일치하지만 지원하지 않는 형식입니다. 연결 단계(join)의 파일과 해당 지문을 받아 다시 선택하세요.');
    const matchesWriter = value => text === value || text === value.replace(/[^\x00-\x7e]/g,
      c => '\\u' + c.charCodeAt(0).toString(16).padStart(4,'0'));
    requireFlow(text === compact || (drilldown && (matchesWriter(compact) || matchesWriter(sortedFlowText(doc)))) ||
      (doc.stage === 'event_timeline' &&
      text === spacedFlowText(compact)));
    if (!history && refreshPin !== undefined)
      throw new FlowInputError('지문은 일치합니다. 이 파일에는 갱신 지문을 적용할 수 없습니다. 갱신 지문을 지우고 Enter를 누르세요.');
    if (!comparison && environment)
      throw new FlowInputError('지문은 일치합니다. 이 파일에는 비교 환경을 적용할 수 없습니다. 비교 환경을 지우고 Enter를 누르세요.');
    if (drilldown) {
      requireFlow(refreshPin === undefined && !environment);
      if (downstream === 'eventIntervals' || ['intervalRequests','retryLineage','executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream)) {
        const {parallel,componentDependencyCutSuccessorEventIntervals:saved} = doc.evidence;
        const requests = ['intervalRequests','retryLineage','executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream);
        const segments = (requests ? saved : parallel.pm_core_cut_successor_event_intervals).converging;
        if (requests) {
          const outcomes = (['retryLineage','executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream) ? doc.evidence.componentDependencyCutIntervalRequestOutcomes :
            parallel.pm_core_cut_interval_request_outcomes).converging;
          if (['retryLineage','executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream)) {
            const links = ['executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream) ? doc.evidence.componentDependencyCutIntervalRetryLineage : parallel.pm_core_cut_interval_retry_lineage;
            if (['executionPaths','componentVersions','componentCalls','componentTargets'].includes(downstream)) {
              const paths = (['componentVersions','componentCalls','componentTargets'].includes(downstream) ? doc.evidence.componentDependencyCutRetryExecutionPaths :
                parallel.pm_core_cut_retry_execution_paths).converging;
              if (['componentVersions','componentCalls','componentTargets'].includes(downstream)) {
                const versions = (['componentCalls','componentTargets'].includes(downstream) ? doc.evidence.componentDependencyCutRetryComponentVersions :
                  parallel.pm_core_cut_retry_component_versions).converging;
                if (['componentCalls','componentTargets'].includes(downstream)) {
                  const targets = downstream === 'componentTargets';
                  const calls = (targets ? doc.evidence.componentDependencyCutRetryComponentCalls : parallel.pm_core_cut_retry_component_calls).converging;
                  if (targets) {
                    const result = (showOwners ? doc.evidence.componentDependencyCutRetryComponentTargets :
                      parallel.pm_core_cut_retry_component_targets).converging;
                    if (showOwners) {
                      const owners = (showRoles ? doc.evidence.componentDependencyCutRetryComponentTargetOwners :
                        parallel.pm_core_cut_retry_component_target_owners).converging;
                      if (showRoles) {
                        const roles = showTransfers ? doc.evidence.componentDependencyCutRetryComponentTargetTeams :
                          parallel.pm_core_cut_retry_component_target_teams;
                        requireFlow(canonical(roles.actual) === canonical({origin:'recorded',status:'unknown',reason:'missing_scope'}));
                        if (roles.converging.prior || roles.converging.following)
                          requireFlow(owners.prior && owners.following && roles.converging.componentOwnersSha256 ===
                            await sha256(new TextEncoder().encode(recurrenceText(owners))));
                        roleView = {teams:roles.converging,transfers:showTransfers ?
                          await targetSuccessorLines(parallel.pm_core_cut_retry_target_team_successors,roles.converging,result) : null};
                      }
                      if (owners.prior || owners.following)
                        requireFlow(owners.componentTargetsSha256 === await sha256(new TextEncoder().encode(recurrenceText(result))));
                    }
                    if (result.prior || result.following)
                      requireFlow(result.componentCallsSha256 === await sha256(new TextEncoder().encode(recurrenceText(calls))));
                  }
                  if (calls.prior || calls.following)
                    requireFlow(calls.componentVersionsSha256 === await sha256(new TextEncoder().encode(recurrenceText(versions))));
                }
                if (versions.prior || versions.following)
                  requireFlow(versions.executionPathsSha256 === await sha256(new TextEncoder().encode(recurrenceText(paths))));
              }
              if (paths.prior || paths.following)
                requireFlow(paths.lineageSha256 === await sha256(new TextEncoder().encode(recurrenceText(links.converging))));
            }
            if (links.converging.relation) {
              const hash = await sha256(new TextEncoder().encode(recurrenceText(outcomes)));
              for (const row of [links.converging,links.independent])
                requireFlow(row.requestOutcomesSha256 === hash);
            }
          }
          if (outcomes.intervals)
            requireFlow(outcomes.intervalsSha256 === await sha256(new TextEncoder().encode(recurrenceText(segments))));
        }
        if (segments.intervals) {
          const recurrence = doc.evidence.componentDependencyCutSuccessorEventRecurrence.converging;
          requireFlow(segments.recurrenceSha256 === await sha256(new TextEncoder().encode(recurrenceText(recurrence))));
        }
      }
      if (neighbors) return {assets:peerAssetNeighbors(doc.evidence,matrix,teams,builds,timeline,segmentView,assignmentView,assetView,contactView,eventView,componentView,impactView,impactRequestView,requestSegmentView,methodView,callerView,siteView,changeView,deploymentView,replacementView,outcomeView,downstream,showOwners,roleView),digest:expected};
      if (requestAssets) return {assets:peerRequestAssets(doc.evidence),digest:expected};
      if (requests) return {assets:peerRequests(doc.evidence),digest:expected};
      if (peerClaims) return {assets:peerOwners(doc.evidence),digest:expected};
      if (events) return {assets:peerEvents(doc.evidence),digest:expected};
      if (workload) return {assets:peerWorkload(doc.evidence),digest:expected};
      return {assets:assetDrilldown(doc.evidence,incidents,validity,delta,owners,peers),digest:expected};
    }
    if (doc.stage === 'pm_counterexample_readiness') {
      requireFlow(refreshPin === undefined && !environment);
      return {comparisons:comparisonChoices(doc.evidence),digest:expected};
    }
    if (doc.stage === 'incident_brief') {
      requireFlow(refreshPin === undefined);
      const group = doc.evidence.parallel.resource_changes;
      fields(group,'actual controls synthetic');
      return {changes:[changeSet(group.actual,environment),changeSet(group.synthetic,environment)],digest:expected};
    }
    if (doc.stage === 'event_timeline') {
      requireFlow(refreshPin === undefined);
      return {...readTimeline(doc.evidence,environment),digest:expected};
    }
    if (doc.stage === 'asset_impact') {
      requireFlow(refreshPin === undefined);
      return {impact:readImpact(doc.evidence,environment),digest:expected};
    }
    requireFlow(['join','improve'].includes(doc.stage) && !environment);
    fields(doc.evidence,history ? 'history origin refreshSha256 relations' : 'collectionSha256 origin relations stored');
    if (refreshPin !== undefined && (!digestValid(refreshPin) || doc.evidence.refreshSha256 !== refreshPin))
      throw new FlowInputError('갱신 지문이 일치하지 않습니다. 갱신 기록을 확인하고 지문을 고친 뒤 Enter를 누르세요.');
    const {origin,relations,collectionSha256} = doc.evidence;
    const s = history ? doc.evidence.history.refresh.collection : doc.evidence.stored;
    fields(s,'buildSha256 conflictingSpans logSha256 matchedSpans mismatchedSpans rejectedBatches sourceSha256 status traces');
    requireFlow([s.buildSha256,s.logSha256,s.sourceSha256].every(digestValid) &&
      [s.matchedSpans,s.mismatchedSpans,s.rejectedBatches,s.conflictingSpans].every(countValid) &&
      Array.isArray(s.traces) && s.traces.length <= 512 && Array.isArray(relations) &&
      relations.length === s.traces.length && (origin === 'recorded' || origin === 'synthetic' && relations.length === 1));
    if (!history) {
      requireFlow(digestValid(collectionSha256) && await fingerprint({
        schema:doc.schema,stage:'store',previous:collectionSha256,evidence:s}) === doc.previous);
    }
    const seen = new Set();
    let total = 0;
    const tick = v => typeof v === 'string' && /^[0-9]{1,20}$/.test(v) && BigInt(v)>0n && BigInt(v)<2n**64n;
    const rows = s.traces.map((t,i) => {
      fields(t,'endUnixNano spanCount startUnixNano traceSha256');
      requireFlow(digestValid(t.traceSha256) && !seen.has(t.traceSha256) &&
        relations[i].traceSha256 === t.traceSha256 && countValid(t.spanCount) && t.spanCount > 0 &&
        tick(t.startUnixNano) && tick(t.endUnixNano) && BigInt(t.startUnixNano) <= BigInt(t.endUnixNano));
      seen.add(t.traceSha256);
      total += t.spanCount;
      return {trace:t,lines:relationLines(relations[i],origin,history)};
    });
    const incomplete = s.rejectedBatches || s.conflictingSpans;
    const status = rows.length ? (incomplete || s.mismatchedSpans ? 'partial' : 'matched') :
      (s.mismatchedSpans && !incomplete ? 'mismatch' : 'unresolved');
    requireFlow(total === s.matchedSpans && s.status === status);
    const references = history ? {update:await checkHistory(doc,s)} :
      {joinPins:{collectionSha256,storeSha256:doc.previous}};
    return {origin,rows,stored:s,digest:expected,...references,
      ...(refreshPin === undefined ? {} : {verifiedRefresh:refreshPin})};
  }
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = {distinctRequestLines, reviewAgentPair, pairRecord, readPairRecord, compareJoinFiles, targetSuccessorLines, targetTeamLines, ownerLines, targetLines, componentCallLines, versionLines, executionLines, retryDetails, intervalRequests, recurrenceText, intervalDetails, siblingEventDetails, siblingSpanDetails, siblingRequestDetails, siblingLines, cutContactLines, cutAssetComparison, commonEdgeVersions, dependencyComparison, serviceRecurrence, serviceDestinations, sharedEventHandoff, sharedFailureEvents, peerOutcomes, sharedUsers, downstreamContacts, failureCalls, changeOutcomes, changeReplacement, changeDeployments, siteChanges, callerSites, methodCallers, segmentMethods, requestSegments, impactRequests, componentImpact, componentViews, assetEvents, assetContacts, segmentAssets, requestTeams, segmentRequests, buildTimeline, verificationRecord, bindFlowInputs, readFlow, orderedEvents, restore, selectedRow, callTarget, runtimeRenderer, matchingSpanLabel};
    return;
  }
  const $ = id => document.getElementById(id);
  function attachSiteJump(result, edges, sites) {
    const jump = node('button',null,'합성 호출 지점 바로가기');
    jump.type = 'button';
    const detail = node('details');
    const heading = node('summary',null,sites.title);
    detail.append(heading,...sites.lines.map(line => node('p',null,line)));
    if (sites.changes) {
      const changes = node('details');
      const title = node('summary',null,sites.changes.title);
      const back = node('button',null,'호출 지점으로 돌아가기');
      back.type = 'button';
      back.addEventListener('click', () => {
        changes.open = false;
        title.focus();
      });
      changes.append(title,back,...sites.changes.lines.map(line => node('p',null,line)));
      const pairs = sites.changes.pairs;
      if (pairs) {
        changes.append(muted('실측 자료에는 다른 배포를 비교할 범위가 없습니다.'));
        const comparison = node('details');
        const summary = node('summary',null,pairs.title);
        const returnButton = node('button',null,'원래 변경으로 돌아가기');
        returnButton.type = 'button';
        returnButton.addEventListener('click', () => {
          comparison.open = false;
          title.focus();
        });
        comparison.append(summary,returnButton,...pairs.lines.map(line => node('p',null,line)));
        if (pairs.next) {
          comparison.append(muted('실측 자료에는 후속 배포를 확인할 범위가 없습니다.'));
          if (pairs.next.lines.length) {
            const replacement = node('details');
            const trigger = node('summary',null,pairs.next.title);
            const backToDeployment = node('button',null,'원래 배포로 돌아가기');
            backToDeployment.type = 'button';
            backToDeployment.addEventListener('click', () => {
              replacement.open = false;
              trigger.focus();
            });
            replacement.append(trigger,backToDeployment,...pairs.next.lines.map(line => node('p',null,line)));
            const outcomes = pairs.next.outcomes;
            if (outcomes) {
              replacement.append(muted('실측 자료에는 교체 전후 요청을 비교할 범위가 없습니다.'));
              if (outcomes.lines.length) {
                const panel = node('details');
                const entry = node('summary',null,outcomes.title);
                const back = node('button',null,'후속 빌드 비교로 돌아가기');
                back.type = 'button';
                back.addEventListener('click', () => {
                  panel.open = false;
                  entry.focus();
                });
                panel.append(entry,back);
                const calls = outcomes.calls;
                if (calls) panel.append(muted('실측 자료에는 하위 호출을 확인할 범위가 없습니다.'));
                if (calls?.notice) panel.append(muted(calls.notice));
                outcomes.lines.forEach((line,i) => {
                  panel.append(node('p',null,line));
                  if (!calls?.failure || outcomes.failures.get(calls.failure) !== i) return;
                  const detail = node('details');
                  const open = node('summary',null,calls.title);
                  const close = node('button',null,'실패 요청으로 돌아가기');
                  close.type = 'button';
                  close.addEventListener('click', () => {
                    detail.open = false;
                    open.focus();
                  });
                  detail.append(open,close,...calls.lines.map(text => node('p',null,text)));
                  function appendCallDetail(title,lines,notice,parent=detail,label='같은 하위 호출로 돌아가기',returnTarget) {
                    const contacts = node('details');
                    const summary = node('summary',null,title);
                    const back = node('button',null,label);
                    back.type = 'button';
                    back.addEventListener('click', () => {
                      contacts.open = false;
                      (returnTarget ?? summary).focus();
                    });
                    contacts.append(summary,back,...lines.map(text => node('p',null,text)));
                    parent.append(muted(notice),contacts);
                    return contacts;
                  }
                  if (calls.contacts) appendCallDetail(calls.contacts.title,calls.contacts.lines,
                    '실측 자료에는 담당 팀과 소유권을 확인할 범위가 없습니다.');
                  if (calls.shared) {
                    const deployments = appendCallDetail('하위 호출 '+calls.contacts.callNumber+' · 같은 자원을 쓰는 다른 배포',
                      calls.shared,'실측 자료에는 공유 배포를 확인할 범위가 없습니다.');
                    if (calls.peer?.notice) deployments.append(muted(calls.peer.notice));
                    else if (calls.peer) {
                      const {title,lines,events} = calls.peer;
                      const requests = appendCallDetail(title,lines,
                        '실측 자료에는 공유 배포의 요청을 확인할 범위가 없습니다.',deployments,'같은 공유 배포로 돌아가기');
                      if (events?.notice) requests.append(muted(events.notice));
                      else if (events) {
                        const request = requests.children[requests.children.length-events.fromEnd];
                        request.tabIndex = -1;
                        const handoff = calls.peer.handoff;
                        if (handoff?.notice) result.append(muted(handoff.notice));
                        else if (handoff) attachEventHandoff(result,handoff,request);
                        const detail = appendCallDetail(events.title,events.lines,
                          '실측 자료에는 보안 사건을 확인할 범위가 없습니다.',requests,'같은 실패 요청으로 돌아가기',request);
                        request.after(detail.previousElementSibling,detail);
                      }
                    }
                  }
                  panel.append(detail);
                });
                replacement.append(panel);
              } else replacement.append(muted(outcomes.title));
            }
            comparison.append(replacement);
          } else comparison.append(muted(pairs.next.title));
        }
        changes.append(comparison);
      }
      detail.append(muted('실측 자료에는 변경을 확인할 범위가 없습니다.'),changes);
    }
    edges.append(detail);
    jump.addEventListener('click', () => {
      for (let item = detail; item; item = item.parentElement.closest('details')) item.open = true;
      heading.focus();
      heading.scrollIntoView({block:'center'});
    });
    result.append(jump,muted('실측 자료에는 호출 지점을 확인할 범위가 없습니다.'));
  }

  const node = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };
  const box = (cls, ...items) => {
    const n = node('div', cls);
    n.append(...items);
    return n;
  };
  function button(text, fn, cls = 'btn') {
    const b = node('button', cls, text);
    b.type = 'button';
    b.addEventListener('click', fn);
    return b;
  }
  const css = node('link');
  css.rel = 'stylesheet';
  css.href = '/unified.css';
  document.head.append(css);
  const pages = {
    overview: ['▦', '전사 현황', 'WORKSPACE OVERVIEW', '이 워크스페이스에 연결된 서비스와 수집 상태를 확인합니다.'],
    source: ['⌁', '서비스 분석', 'SERVICE INTELLIGENCE', 'API와 메서드에서 출발해 선택한 버전의 호출 후보와 실행 기록을 확인합니다.'],
    services: ['◫', '빌드·Trace', 'BUILD & TRACE', '빌드를 고른 뒤 Trace 탭에서 실행 기록을 선택하세요. 같은 Trace를 다른 빌드와 대조할 수도 있습니다.'],
    flow: ['◎', '요청 근거', 'REQUEST EVIDENCE', '저장한 요청의 빌드와 배포 근거를 확인합니다. 파일은 이 탭에서만 읽습니다.'],
    infra: ['⬡', '인프라·자산', 'INFRASTRUCTURE', '서비스와 실제 배포 자원의 연결 상태를 확인합니다.'],
    sre: ['◇', '운영·보안', 'RELIABILITY', '소스 수집 상태와 분석 한계를 확인합니다. 보안 이벤트는 연결 전입니다.'],
    automation: ['↗', '자동화', 'WORKFLOW', '로컬 자동 개발 작업의 마지막 인계 기록입니다.'],
    connectors: ['⌾', '플랫폼 관리', 'CONNECTIONS', '연결된 데이터의 범위와 출처를 확인합니다.']
  };
  const issues = {
    restricted: '서비스 분석을 읽을 권한이 없습니다.',
    unavailable: '로컬 서비스 분석 서버에 연결할 수 없습니다.',
    changed: '분석본이 바뀌었거나 버전이 다릅니다. 새로고침 후 다시 선택하세요.',
    contract: '분석 서버의 응답 형식을 확인할 수 없습니다.',
    too_large: '조회 결과가 화면 표시 한도를 넘었습니다.',
    unpinned: '분석본 버전을 고정할 수 없어 연결을 보류했습니다.'
  };
  const phases = {ready:'다음 작업 대기', claimed:'작업 인수', sent:'요청 전송', dispatching:'전송 확인 중',
    parked:'검토 대기', unknown:'기록 확인 불가', disabled:'연결 전'};
  const short = value => value ? String(value).slice(0, 12) : '미확인';
  const date = value => value && Number.isFinite(new Date(value).getTime()) ?
    new Date(value).toLocaleString('ko-KR') : '미확인';
  const muted = text => node('p', 'u-muted', text);
  const badge = (label, ok = false) => node('span', 'badge ' + (ok ? 'green' : 'amber'), label);
  const label = text => node('span', 'u-label', text);
  const title = text => node('h2', 'u-title', text);
  const go = (text, key, cls) => button(text, () => { location.hash = key; }, cls);
  const tab = (text, selected, fn) => {
    const b = button(text, fn, 'u-tab');
    b.setAttribute('aria-pressed', String(selected));
    return b;
  };
  for (const id of ['platformNav','platformMobileNav']) {
    const nav = $(id);
    nav.replaceChildren();
    for (const [key, [icon, name]] of Object.entries(pages)) {
      const b = go(name, key, '');
      b.dataset.page = key;
      if (id === 'platformNav') {
        const symbol = node('span', 'nav-icon', icon);
        symbol.setAttribute('aria-hidden', 'true');
        b.prepend(symbol);
        nav.append(box('nav', b));
      } else nav.append(b);
    }
  }
  const host = $('platformPlaceholder');
  host.className = 'unified';
  host.setAttribute('aria-labelledby', 'platformTitle');
  const refresh = button('↻ 새로고침', () => show(true));
  document.querySelector('.page-head .actions').replaceChildren(refresh);
  document.querySelector('.top-right a').textContent = '제품 데모 ↗';
  $('platformTitle').tabIndex = -1;
  $('main').tabIndex = -1;
  document.querySelector('.skip-link[href="#main"]').addEventListener('click', event => {
    event.preventDefault();
    $('main').focus();
  });
  const state = {...initial};
  let linked, feed, poll, reloadRuntime;
  let builds, summary, activity, page, epoch = 0, controller, selection;
  function next() {
    reloadRuntime = null;
    controller?.abort();
    controller = new AbortController();
    return ++epoch;
  }
  async function read(route, params = {}) {
    const response = await fetch('/api/platform/' + route + '?' + new URLSearchParams(params),
      {signal:controller.signal, headers:{Accept:'application/json'}});
    if (response.status === 403 || response.status === 401) throw new Error(issues.restricted);
    if (!response.ok) throw new Error(issues.unavailable);
    if (response.headers.get('X-JJAM-TONG-Evidence-Mode') !== 'local-read-only') throw new Error(issues.contract);
    const data = await response.json();
    if (data.problem) throw new Error(issues[data.problem] || issues.contract);
    return data;
  }
  function errorBox(message) {
    const el = box('panel u-card u-warning', title('조회하지 못했습니다'), muted(message),
      button('다시 조회', () => show(true)));
    el.setAttribute('role', 'alert');
    return el;
  }
  function showActivity() {
    const a = activity || {state:'unknown'};
    const status = a.paused ? '후속 실행 보류' : phases[a.state] || phases.unknown;
    const panel = box('panel u-card', label('자동 개발 · 마지막 기록'), title(status));
    if (a.issue) {
      const link = node('a','u-issue', '#' + a.issue + ' · GitHub 이슈 보기 ↗');
      link.href = 'https://github.com/DDINGJOO/JJAM-TONG/issues/' + a.issue;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      panel.append(link);
    }
    if (a.updatedAt) panel.append(muted('기록 시각 · ' + date(a.updatedAt * 1000)));
    if (page === 'automation') {
      if (a.lastFinishedAt) panel.append(muted('이전 작업 종료 · ' + date(a.lastFinishedAt * 1000)));
      panel.append(muted('마지막 인계 상태만 표시합니다. 작업의 성공 여부와 현재 실행 여부는 별도로 확인해야 합니다.'));
    } else panel.append(go('인계 내역 보기 →', 'automation', 'u-link'));
    return panel;
  }
  function remember(push) {
    const entry = {...state, generation:summary.generation, selection};
    if (push) history.pushState(entry, '');
    else history.replaceState(entry, '');
  }
  function forget() {
    summary = null;
    selection = null;
    Object.assign(state, initial);
  }
  function fail(message, ...extra) {
    forget();
    if (page === 'source') history.replaceState(null, '');
    host.replaceChildren(errorBox(message), ...extra);
  }
  function warnIfPartial() {
    const m = summary.metrics;
    const flags = [];
    if (!['CURRENT','PINNED'].includes(summary.status)) flags.push('현재 분석본 상태 · ' + (summary.status || '미확인'));
    if (m.failedFiles !== 0 || m.parsedFiles !== m.sourceFiles || m.sourceFiles == null)
      flags.push('현재 분석본 파싱 범위 · ' + fmt(m.parsedFiles) + ' / ' + fmt(m.sourceFiles));
    if (flags.length) {
      const notice = box('panel u-card u-warning', title('수집 상태를 확인하세요'), muted(flags.join(' · ')));
      notice.setAttribute('role', 'status');
      host.prepend(notice);
    }
  }
  function summaryCard() {
    const {service:s, status, generation, comparison} = summary;
    const ok = ['CURRENT','PINNED'].includes(status) && summary.metrics.failedFiles === 0 &&
      summary.metrics.sourceFiles != null && summary.metrics.sourceFiles === summary.metrics.parsedFiles;
    const card = box('panel u-card',
      box('u-between', label('서비스 · 소스 분석'), badge(ok ? (summary.linkedBuild ? '빌드 연결됨' : '현재 분석본') : '수집 상태 확인 필요', ok)),
      title(s.name || '서비스명 미확인'),
      muted('커밋 ' + short(s.revision) + (s.dirty ? ' · 미커밋 변경 포함' : '') + ' · ' + date(s.capturedAt)));
    if (summary.linkedBuild) card.append(muted('연결한 모듈 · ' + summary.linkedBuild.module + ' · ' + summary.linkedBuild.build));
    const counts = comparison.counts;
    if (comparison.availability === 'AVAILABLE' && counts) {
      card.append(box('u-changes', ...[['추가','added'],['수정','modified'],['삭제','removed'],['영향','impacted']]
        .map(([k,v]) => node('span','', k + ' ' + fmt(counts[v])))));
    } else card.append(muted('비교할 이전 분석본이 확인되지 않았습니다.'));
    const detail = node('details','u-details');
    detail.append(node('summary','','분석본 식별 정보'),muted('수집 세대 · ' + generation),
      muted('소스 지문 · ' + (s.sourceSha256 || '미확인')),muted('커밋 · ' + (s.revision || '미확인')));
    card.append(detail);
    if (page !== 'source') card.append(go('서비스 분석 열기 →','source','btn primary'));
    return card;
  }
  function metrics() {
    const m = summary.metrics;
    return box('u-metrics', ...[['현재 API',m.routeCount],['메서드',m.methodCount],['정적 호출 관계',m.edgeCount],
      ['미해결 호출',m.unresolvedCallCount]].map(([k,v]) => box('panel u-stat', label((summary.linkedBuild ? '전체 소스 · ' : '') + k), node('strong','',fmt(v)))));
  }
  function health() {
    const m = summary.metrics;
    return box('panel u-card',label('분석 범위'),title('소스 파일 ' + fmt(m.parsedFiles) + ' / ' + fmt(m.sourceFiles)),
      muted('파싱 실패 ' + fmt(m.failedFiles) + '건 · 미해결 호출 ' + fmt(m.unresolvedCallCount) + '건'),
      muted('파싱한 파일의 정적 분석 결과입니다. 실제 요청 수나 장애 건수와는 다릅니다.'));
  }
  function buildSummary() {
    if (!builds) return '빌드 출처 미확인';
    if (!builds.snapshots) return '연결된 분석본 없음';
    return '빌드 ' + fmt(builds.builds) + '개 · Trace ' + fmt(builds.traces) + '건';
  }
  function buildPanel() {
    const modules = builds?.modules || [];
    const origin = modules.length ? ' · ' + modules.slice(0, 3).join(', ') + (modules.length > 3 ? ' 외' : '') : '';
    return box('panel u-card u-builds',label('로컬 빌드 분석본' + origin),title(buildSummary()),
      muted(feed ? feedMessage() : '저장된 요청을 빌드별로 대조합니다.'),
      go('빌드·Trace 열기 →','services','u-link'));
  }
  function graphView(data) {
    const labels = data.methods.map(m => (m.className || '').split('.').pop() + '.' + m.name);
    const names = new Map(data.methods.map((m,i) => {
      const suffix = labels.indexOf(labels[i]) === labels.lastIndexOf(labels[i]) ? '' : ' [' + (i + 1) + ']';
      return [m.id, labels[i] + suffix];
    }));
    const graph = box('u-flow', label('정적 호출 후보 · 최대 3단계'),
      muted('커밋 ' + short(data.identity.revision) + ' · ' + (data.status || '미확인')));
    if (data.status !== 'STATIC_CANDIDATES' || data.boundaryCount || data.reasons?.length)
      graph.append(badge('일부 관계 미확인 · ' + (data.reasons?.join(', ') || fmt(data.boundaryCount))));
    if (!data.edges.length) graph.append(muted('표시할 호출 후보가 없습니다.'));
    const info = muted('');
    let active;
    for (const edge of data.edges) {
      const target = callTarget(data.methods, edge.target);
      const end = node('code', '');
      const row = box('u-edge', node('code','',names.get(edge.source) || '미확인'),
        node('span','','→'), end);
      if (target) {
        const name = names.get(target.id);
        const toggle = button(name, () => {
          active?.setAttribute('aria-expanded', 'false');
          info.remove();
          if (active === toggle) {
            active = null;
            return;
          }
          active = toggle;
          toggle.setAttribute('aria-expanded', 'true');
          info.textContent = [target.className || '클래스 미확인', target.signature || '서명 미확인',
            '모듈 ' + (target.module || '미확인')].join(' · ');
          row.after(info);
        }, 'u-link');
        toggle.setAttribute('aria-label', name + ' 호출 대상 상세');
        toggle.setAttribute('aria-expanded', 'false');
        end.append(toggle);
      } else end.textContent = '대상 미확인';
      graph.append(row);
    }
    const detail = node('details','u-details');
    detail.append(node('summary','','메서드 서명과 소스 지문'),muted(data.identity.sourceSha256 || '미확인'));
    for (const m of data.methods) detail.append(muted(names.get(m.id) + ' · ' + m.module + ' · ' + m.className + ' · ' + m.signature));
    graph.append(detail);
    return graph;
  }
  async function select(item, btn, detail) {
    const rev = next();
    selection = {version:item.version, id:item.id};
    for (const b of host.querySelectorAll('.u-row')) b.setAttribute('aria-pressed',String(b === btn));
    const endpoint = state.kind === 'endpoints';
    const methodId = endpoint ? item.handlerId : item.id;
    const params = {version:item.version, generation:summary.generation};
    detail.replaceChildren(badge(item.version === 'baseline' ? '이전 분석본' : '현재 분석본', true),
      title(btn.querySelector('strong').textContent),muted(item.module || '모듈 미확인'));
    try {
      if (methodId) {
        const data = await read('graph', {...params, method_id:methodId});
        if (rev !== epoch) return;
        detail.append(graphView(data));
      } else detail.append(muted('처리 메서드를 확인할 수 없습니다.'));
      const section = box('u-flow u-runtime');
      detail.append(section);
      const renderRuntime = runtimeRenderer(section);
      const lookup = async () => {
        const trace = await read('runtime', {...params, [endpoint ? 'endpoint_id':'method_id']:item.id});
        if (rev !== epoch) return;
        const found = ['AVAILABLE','PARTIAL'].includes(trace.availability);
        const message = found ? '연결된 Trace ' + trace.traces.length + (trace.hasMore ? '+' : '') + '건' :
          ({NOT_CONFIGURED:'Trace 연결 전', EMPTY:'일치하는 실행 기록 없음',
            UNRESOLVED:'메서드 연결 미확인', MISMATCH:'빌드 또는 수집 설정 불일치'})[trace.availability] || 'Trace 확인 필요';
        const children = [label('요청 실행 기록'), title(message)];
        const buttons = [];
        if (trace.availability === 'PARTIAL') children.push(muted('부분 수집 · 일부 실행 기록을 확인할 수 없습니다.'));
        if (found && trace.traces.length && trace.basis) children.push(muted(endpoint ?
          '같은 빌드의 처리 메서드에서 찾은 후보입니다. 요청 경로는 직접 확인되지 않았습니다.' :
          '같은 빌드에서 클래스와 메서드 이름이 일치하는 유일한 후보입니다.'));
        if (found) for (const t of trace.traces) {
          if (!trace.ref) { children.push(muted(t.traceId)); continue; }
          const spans = matchingSpanLabel(t, trace.errorCountsByTrace);
          const open = button('Trace ' + short(t.traceId) + ' · ' + spans + ' →', () => {
            if (rev !== epoch) return;
            location.hash = 'services';
            document.dispatchEvent(new CustomEvent('open-linked-trace', {detail:{
              ref:trace.ref, traceId:t.traceId, generation:params.generation}}));
          },'u-link');
          open.title = t.traceId;
          buttons.push({button:open, id:t.traceId});
          children.push(open);
        }
        if (trace.reasons?.length) children.push(muted(trace.reasons.join(' · ')));
        if (trace.basis && feed) children.push(muted(feedMessage()));
        renderRuntime(trace.ref, children, buttons);
      };
      await lookup();
      if (rev === epoch && summary.linkedBuild) reloadRuntime = async () => {
        try { await lookup(); } catch (e) { if (rev === epoch) fail(e.message); }
      };
    } catch (e) {
      if (rev !== epoch) return;
      if ([issues.restricted, issues.changed, issues.contract].includes(e.message)) fail(e.message);
      else detail.append(errorBox(e.message));
    }
  }
  async function catalog() {
    const rev = next();
    const form = node('form','u-search');
    const input = node('input');
    input.type = 'search';
    input.maxLength = 150;
    input.value = state.q;
    input.placeholder = state.kind === 'methods' ? '메서드·클래스 검색' : 'API 경로 검색';
    input.setAttribute('aria-label',input.placeholder);
    const submit = node('button','btn primary','검색');
    form.append(input,submit);
    const change = patch => {
      Object.assign(state,{offset:0},patch);
      selection = null;
      remember(true);
      catalog();
    };
    form.addEventListener('submit', e => { e.preventDefault(); change({q:input.value.trim()}); });
    const mode = box('u-group', ...[['endpoints','API'],['methods','메서드']].map(([k,v]) =>
      tab(v, state.kind === k, () => change({kind:k,q:''}))));
    const version = box('u-group', ...[['current',state.kind === 'endpoints' && summary.comparison.availability === 'AVAILABLE' ? '현재·변경' : '현재'],['baseline','이전']].map(([k,v]) =>
      tab(v, state.version === k, () => change({version:k}))));
    version.lastChild.disabled = summary.comparison.availability !== 'AVAILABLE';
    const list = box('u-list',muted('목록을 조회하고 있습니다.'));
    const detail = box('panel u-card u-detail', title('항목을 선택하세요'), muted('호출 후보와 같은 버전의 실행 기록을 조회합니다.'));
    detail.setAttribute('aria-live','polite');
    const status = box('u-between',label(summary.service.name || '서비스명 미확인'),
      label(state.version === 'baseline' ? '이전 분석본 · 파싱 범위 미확인' :
        '현재 커밋 ' + short(summary.service.revision) + (summary.service.dirty ? ' · 미커밋 변경 포함' : '')));
    const linkedBuild = summary.linkedBuild;
    const context = box('u-between', status);
    if (linkedBuild || location.hash === '#source-remote') {
      context.append(label(linkedBuild ? linkedBuild.module + ' · ' + linkedBuild.build : '별도 소스 분석 서버'),
        go(linkedBuild ? '다른 서비스 분석 보기' : '연결한 빌드로 돌아가기',linkedBuild ? 'source-remote' : 'source','u-link'));
    }
    host.replaceChildren(context,box('u-tools',mode,...(linkedBuild ? [] : [version]),form),
      box('u-grid u-explore',box('panel u-card',list),detail));
    warnIfPartial();
    try {
      const result = await read('catalog', {...state, generation:summary.generation});
      if (rev !== epoch) return;
      list.replaceChildren(label('검색 결과 ' + fmt(result.total) + '건'));
      if (result.hiddenCount) list.append(muted('필터로 숨긴 항목 ' + fmt(result.hiddenCount) + '건'));
      if (!result.items.length) list.append(muted('조건에 맞는 항목이 없습니다.'));
      const chosen = selectedRow(result.items, selection);
      if (selection && !chosen) {
        selection = null;
        remember(false);
        detail.replaceChildren(title('이 목록에서 선택했던 항목을 확인할 수 없습니다.'));
      }
      for (const item of result.items) {
        const row = button('', () => {
          if (row.getAttribute('aria-pressed') === 'true') return;
          select(item,row,detail);
          remember(true);
        },'u-row');
        const api = state.kind === 'endpoints';
        const info = api ? item.httpMethod + ' ' + item.path : item.name + ' ' + item.signature;
        row.append(node('strong','',info),node('small','',[
          item.version === 'baseline' ? '이전' : '현재', api ? item.changeStatus : item.className, item.module
        ].filter(Boolean).join(' · ')));
        list.append(row);
        if (item === chosen) select(item,row,detail);
      }
      const back = button('이전 목록',() => change({offset:Math.max(0,state.offset - 20)}));
      const more = button('다음 목록',() => change({offset:state.offset + result.items.length}));
      back.disabled = state.offset === 0;
      more.disabled = !result.hasMore || !result.items.length;
      if (state.offset || result.hasMore) list.append(box('u-between',back,more));
    } catch (e) {
      if (rev === epoch) fail(e.message);
    }
  }
  function impactSection(name,impact) {
    const section = box('u-card',node('strong',null,name));
    const {status,reason,candidates} = impact;
    if (status === 'restricted' || status === 'mismatch' || !impact.resource) {
      const gaps = {missing_scope:'조직·환경 또는 자산 정보 부족',missing_time:'시점 정보 부족',
        missing_inventory:'자산 목록 미수집'};
      section.append(muted(status === 'restricted' ? '접근 제한' : status === 'mismatch' ?
        '환경 불일치' : '자산 매핑 미확인 · ' + gaps[reason]));
      return section;
    }
    const detail = node('details');
    detail.append(node('summary',null,'자산 ' + impact.resource.join(' / ') +
      ' · 영향 후보 ' + candidates.length + '건' + (status === 'partial' ? ' · 부분 수집' : '')));
    section.append(muted('조직 ' + impact.organization + ' · 환경 ' + impact.environment +
      ' · 기준 시점 ' + impact.validAt + ' · 인지 시점 ' + impact.knownAt),detail);
    if (!candidates.length) detail.append(muted('확인된 연결이 없습니다. 실제 영향은 미확인입니다.'));
    if (impact.ownerConflict) detail.append(node('strong',null,'자산 소유권 충돌 · ' + impact.assetOwners.join(', ')));
    for (const row of candidates) {
      detail.append(node('p',null,'서비스 ' + row.service + ' · 배포 ' + row.deployment + ' · 서비스 담당자 미확인'));
      for (const link of row.evidence) {
        detail.append(muted('출처 ' + link.source + (link.kind === 'observed' ? ' (관측)' : ' (선언)') +
          ' · 자산 소유자 ' + (link.assetOwner ?? '미확인') + ' · 수집 시점 ' + link.collectedAt));
      }
    }
    return section;
  }
  function timelineSection(t) {
    const occurred = button('발생순',() => render(false));
    const known = button('인지순',() => render(true));
    const order = box('u-actions',occurred,known);
    order.setAttribute('role','group');
    order.setAttribute('aria-label','합성 사건 정렬');
    const list = node('ol');
    list.setAttribute('aria-live','polite');
    const phase = {before:'배포 전',at:'배포와 동시',after:'배포 후'};
    function render(byKnown) {
      occurred.setAttribute('aria-pressed',String(!byKnown));
      known.setAttribute('aria-pressed',String(byKnown));
      occurred.style.fontWeight = byKnown ? '400' : '700';
      known.style.fontWeight = byKnown ? '700' : '400';
      list.replaceChildren();
      for (const e of orderedEvents(t.events,byKnown)) {
        list.append(node('li',null,e.reference + ' · 발생 ' + e.occurredAt + '초 (' +
          phase[e.occurredPhase] + ') · 인지 ' + e.knownAt + '초 (' + phase[e.knownPhase] + ')' +
          (e.delaySeconds ? ' · ' + e.delaySeconds + '초 늦게 인지' : '')));
      }
    }
    render(false);
    const controls = node('details');
    controls.append(node('summary',null,'합성 대조군 결과'),
      muted('같은 범위의 빈 결과는 0건입니다. 조회 제한과 수집 공백은 건수를 알 수 없습니다. 다른 환경에서는 자산 매핑을 확인하지 못했습니다.'));
    return box('u-card',node('strong',null,'합성 사건 · ' + t.service + ' · ' + t.deployment +
      ' 배포 ' + t.deployedAt + '초'),muted('환경 ' + t.environment + ' · 발생 범위 ' +
      t.start + '초 이상 ' + t.end + '초 미만 · ' + t.knownAt + '초까지 인지 · ' +
      (t.count ? t.count + '건' : '일치하는 사건 없음')),order,list,controls);
  }
  function changeSection(data,index) {
    const section = box('u-card',node('strong',null,index ? '합성 예제' : '저장 기록'));
    const gaps = {unknown:'자원 변경 미확인 · 비교 근거 부족',partial:'부분 수집',restricted:'조회 제한',
      mismatch:'환경 또는 서비스 불일치'};
    if (data.status !== 'complete') {
      section.append(muted(gaps[data.status]));
      return section;
    }
    const kinds = {created:'목록 추가',deleted:'목록 제외',moved:'이동',replaced:'교체',build_changed:'빌드 변경'};
    section.append(muted([data.organization,data.environment,data.service].join(' / ') +
      ' · ' + data.validAt.join(' → ') + ' · 변경 ' + data.changes.length + '건'));
    for (const change of data.changes) {
      const detail = node('details');
      detail.append(node('summary',null,change.reference + ' · ' + kinds[change.kind] + ' · ' +
        (change.after || change.before).resource.join(' / ')));
      [change.before,change.after].forEach((row,i) => {
        if (!row) return;
        detail.append(node('p',null,(i ? '변경 후 ' : '변경 전 ') + row.resource.join(' / ') +
          ' · 위치 ' + row.slot + ' · 배포 ' + row.deployment + ' · 빌드 ' + row.build +
          ' · 출처 ' + row.source + ' · 수집 시점 ' + row.collectedAt));
        if (row.related) {
          const {request,impact} = row.related;
          detail.append(muted('요청 ' + request.reference + ' · 출처 ' + request.source),
            impactSection('관련 자산',impact));
        } else detail.append(muted('요청과 영향 후보 미확인 · ' + (row.gap || '연결 근거 없음')));
      });
      section.append(detail);
    }
    return section;
  }
  function comparisonSection(choices) {
    const select = node('select');
    const caption = node('label',null,'반증 조건 ');
    caption.append(select);
    choices.forEach(({name}) => select.append(node('option',null,name)));
    const detail = box('u-card');
    detail.setAttribute('aria-live','polite');
    function render() {
      detail.replaceChildren(...choices[select.selectedIndex].lines.map(line => node('p',null,line)));
    }
    select.addEventListener('change',render);
    render();
    return box('u-card',caption,detail);
  }
  function verificationRecord({digest,verifiedRefresh,stored,assets}) {
    const status = stored?.status ?? assets?.recorded?.status;
    const coverage = assets?.partial || status === 'partial' ? 'partial' :
      stored?.status === 'matched' ? 'full' : 'unknown';
    const record = {schema:'jjamtong.verification.v1',fileSha256:digest,verification:'verified',coverage};
    if (verifiedRefresh) record.refreshSha256 = verifiedRefresh;
    return record;
  }
  function downloadRecord(record) {
    const link = document.createElement('a');
    link.download = record.schema === 'jjamtong.pair.v1' ? 'comparison.json' : 'verification.json';
    link.href = URL.createObjectURL(new Blob([JSON.stringify(record)],{type:'application/json'}));
    try { link.click(); }
    finally { setTimeout(() => URL.revokeObjectURL(link.href),0); }
  }
  async function readReceipt(file) {
    if (!file?.size || file.size > 4096)
      throw new FlowInputError('4 KiB 이하의 비어 있지 않은 검증 기록을 선택하세요.');
    const bytes = await file.arrayBuffer();
    try {
      const text = new TextDecoder('utf-8',{fatal:true}).decode(bytes);
      const item = JSON.parse(text);
      const refresh = Object.hasOwn(item,'refreshSha256');
      fields(item,refresh ? 'coverage fileSha256 refreshSha256 schema verification' :
        'coverage fileSha256 schema verification');
      requireFlow(bytes.byteLength === file.size && item.schema === 'jjamtong.verification.v1' &&
        item.verification === 'verified' && digestValid(item.fileSha256) &&
        (!refresh || digestValid(item.refreshSha256)) && ['full','partial','unknown'].includes(item.coverage));
      // Every allowed value is a whitespace-free ASCII token. Reject duplicate keys.
      requireFlow(JSON.stringify(item) === text.replace(/\s/g,''));
      return item;
    } catch {
      throw new FlowInputError('검증 기록이 손상됐거나 지원하지 않는 형식입니다. 기록을 다시 받으세요.');
    }
  }
  function requireUniqueJsonKeys(text) {
    // JSON.parse has checked the grammar. Scan strings and braces with their original keys intact.
    const objects = [];
    for (const [token,quoted,colon] of text.matchAll(/("(?:[^"\\]|\\.)*")(\s*:)?|[{}]/g)) {
      if (token === '{') objects.push(new Set());
      else if (token === '}') objects.pop();
      else if (colon) {
        const keys = objects[objects.length - 1];
        const key = JSON.parse(quoted);
        requireFlow(!keys.has(key));
        keys.add(key);
      }
    }
  }
  async function checkRecoveryReceipt(file, expected, {joinPins,stored,rows}) {
    if (!joinPins)
      throw new FlowInputError('복구 기록은 연결 단계(join)의 파일과 대조할 수 있습니다.');
    const damaged = '복구 기록이 손상됐습니다. 기록과 지문을 다시 받으세요.';
    if (!file.size || file.size > 4096)
      throw new FlowInputError('비어 있지 않은 4 KiB 이하의 복구 기록을 선택하세요.');
    let bytes;
    try {
      bytes = await file.arrayBuffer();
    } catch (error) {
      if (['NotAllowedError','NotReadableError','SecurityError'].includes(error?.name))
        throw new RecoverySelectionError('복구 기록을 읽을 수 없습니다. 브라우저의 파일 읽기 권한을 확인하고 다시 선택하세요.');
      throw new RecoverySelectionError('복구 기록을 읽지 못했습니다. 파일을 확인하고 다시 선택하세요.');
    }
    if (bytes.byteLength !== file.size) throw new FlowInputError(damaged);
    if (await sha256(bytes) !== expected)
      throw new RecoverySelectionError('복구 기록 지문이 일치하지 않습니다. 별도로 받은 지문을 확인하고 기록을 다시 선택하세요.');
    let text, item;
    try {
      text = new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(bytes);
      item = JSON.parse(text);
      requireUniqueJsonKeys(text);
    } catch {
      throw new FlowInputError(damaged);
    }
    if (item?.schema !== 'jjamtong.collection-recovery.v1')
      throw new FlowInputError('지원하지 않는 복구 기록 형식입니다. 수집본 복구 완료 기록을 선택하세요.');
    try {
      fields(item,'collectionSha256 schema storeSha256');
      requireFlow(digestValid(item.collectionSha256) && digestValid(item.storeSha256) && canonical(item) === text);
    } catch {
      throw new FlowInputError(damaged);
    }
    const mismatches = [];
    if (item.collectionSha256 !== joinPins.collectionSha256) mismatches.push('수집본');
    if (item.storeSha256 !== joinPins.storeSha256) mismatches.push('저장본');
    if (mismatches.length)
      throw new FlowInputError('다른 복구 기록입니다. 연결 파일과 ' + mismatches.join('·') + ' 지문이 일치하지 않습니다.');
    if (stored.status === 'partial' || stored.rejectedBatches || stored.conflictingSpans)
      throw new FlowInputError('부분 수집 · 지문은 일치하지만 복구 완료를 확인할 수 없습니다.');
    if (stored.status === 'mismatch')
      throw new FlowInputError('빌드 불일치 · 복구 기록으로 열 수 있는 일치 요청이 없습니다.');
    if (!rows.length)
      throw new FlowInputError('연결할 요청이 없습니다. 수집 상태와 복구 완료 여부를 확인할 수 없습니다.');
    return {receiptSha256:expected,...joinPins};
  }
  function compareJoinFiles(first, second) {
    if (!first.stored || !second.stored || first.update || second.update || first.origin !== second.origin)
      throw new FlowInputError('출처 유형이 같은 연결 단계(join) 파일 두 개를 선택하세요.');
    const a = first.stored, b = second.stored;
    if (a.buildSha256 !== b.buildSha256 || [a,b].some(s => s.status === 'mismatch'))
      throw new FlowInputError('빌드 불일치 · 같은 빌드의 요청을 수집한 파일을 선택하세요.');
    const index = s => new Map(s.traces.map(t => [t.traceSha256,t]));
    const left = index(a), right = index(b);
    const rows = [];
    for (const id of new Set([...left.keys(),...right.keys()])) {
      const before = left.get(id), after = right.get(id);
      const label = !before ? '재수집본에만 관측' : !after ? '첫 파일에만 관측' :
        before.spanCount === after.spanCount && BigInt(before.startUnixNano) === BigInt(after.startUnixNano) &&
        BigInt(before.endUnixNano) === BigInt(after.endUnixNano) ? '요약 일치' : '요약 변경';
      rows.push({id,before,after,label});
    }
    const coverage = s => ({matched:'빌드 일치',partial:'부분 수집',unresolved:'미확인'})[s.status];
    return {first,second,rows,caption:'두 파일 지문 일치 · 첫 파일 ' + coverage(a) +
      ' · 재수집본 ' + coverage(b) + (rows.length ? ' · 요청 ' + rows.length + '건' : ' · 관측된 요청이 없습니다.')};
  }

  async function pairRecord({first,second},traceSha256) {
    const data = {schema:'jjamtong.pair.v1',firstSha256:first.digest,secondSha256:second.digest,traceSha256};
    return {...data,checksum:await fingerprint(data)};
  }

  async function readPairRecord(file,pair) {
    if (!file?.size || file.size > 4096)
      throw new FlowInputError('4 KiB 이하의 비교 기록을 선택하세요.');
    const bytes = await file.arrayBuffer();
    let item;
    try {
      const text = new TextDecoder('utf-8',{fatal:true}).decode(bytes);
      item = JSON.parse(text);
      fields(item,'checksum firstSha256 schema secondSha256 traceSha256');
      const {checksum,...data} = item;
      requireFlow(bytes.byteLength === file.size && JSON.stringify(item) === text.replace(/\s/g,'') &&
        data.schema === 'jjamtong.pair.v1' && [data.firstSha256,data.secondSha256,data.traceSha256].every(digestValid) &&
        checksum === await fingerprint(data));
    } catch {
      throw new FlowInputError('비교 기록의 형식이나 지문이 잘못됐습니다. 기록을 다시 받으세요.');
    }
    if (item.firstSha256 !== pair.first.digest || item.secondSha256 !== pair.second.digest)
      throw new FlowInputError('비교 기록과 파일이 다릅니다. 첫 파일과 재수집본의 순서를 확인하세요.');
    if (!pair.rows.some(row => row.id === item.traceSha256))
      throw new FlowInputError('비교 기록의 요청이 두 파일에 없습니다.');
    return item.traceSha256;
  }

  // Compare the limited analyze_pair response. Never echo fields from an untrusted file.
  async function reviewAgentPair(file, pin, pair, row) {
    if (!file?.size || file.size > 4096) return '4 KiB 이하의 에이전트 비교 결과를 선택하세요.';
    if (!digestValid(pin)) return '별도로 받은 결과 지문 64자리를 입력하세요.';
    try {
      const bytes = await file.arrayBuffer();
      if (bytes.byteLength !== file.size || await sha256(bytes) !== pin)
        return '결과 지문이 다릅니다. 파일과 지문을 다시 확인하세요.';
      const text = new TextDecoder('utf-8',{fatal:true}).decode(bytes);
      const data = JSON.parse(text);
      if (data.status === 'authorization-restricted') return '조회 제한 · 양쪽 파일과 요청의 조회 권한을 확인하세요.';
      if (data.status === 'invalid-evidence') return '분석 실패 · 연결 파일과 비교 기록을 다시 검증하세요.';
      requireFlow(JSON.stringify(data) === text.replace(/\s/g,''));
      fields(data,'buildSha256 first second status');
      if (data.buildSha256 !== pair.first.stored.buildSha256)
        return '빌드 불일치 · 같은 빌드의 분석 결과를 받으세요.';
      let complete = true;
      for (const [name,side,input,trace] of [
        ['첫 파일',data.first,pair.first,row.before],['재수집본',data.second,pair.second,row.after]
      ]) {
        fields(side,'coverage fileSha256 logSha256 observation sourceSha256');
        const stored = input.stored;
        if (side.fileSha256 !== input.digest) return name + ' 불일치 · 두 파일의 순서와 지문을 확인하세요.';
        if (side.sourceSha256 !== stored.sourceSha256 || side.logSha256 !== stored.logSha256)
          return name + ' 출처 불일치 · 소스와 로그 지문을 다시 확인하세요.';
        if (side.observation && side.observation.traceSha256 !== row.id)
          return '다른 요청입니다. 선택한 요청의 비교 결과를 받으세요.';
        if (side.coverage !== stored.status || sortedFlowText(side.observation) !== sortedFlowText(trace ?? null))
          return name + ' 관측 불일치 · 수집 상태와 구간 수, 시각을 다시 확인하세요.';
        if (!trace || stored.status !== 'matched') complete = false;
      }
      requireFlow(data.status === (complete ? 'complete' : 'partial'));
      if (!row.before || !row.after)
        return '대조 일치 · ' + (row.before ? '재수집본' : '첫 파일') + ' 미관측 · 해당 요청의 기록을 추가로 받으세요.';
      return complete ? '대조 일치 · 양쪽 관측과 출처가 분석 결과와 같습니다.' :
        '대조 일치 · 부분 수집 · 누락된 구간을 확인한 뒤 다시 수집하세요.';
    } catch {
      return '결과를 읽을 수 없습니다. 에이전트 비교 결과 JSON을 다시 받으세요.';
    }
  }

  function agentPairPanel(pair,row) {
    const pin = node('input');
    pin.maxLength = 64;
    pin.style.maxWidth = '100%';
    const label = node('label',null,'에이전트 결과의 SHA-256 지문 ');
    label.append(pin);
    const file = node('input');
    file.type = 'file';
    file.accept = '.json,application/json';
    file.hidden = true;
    const status = muted('');
    status.setAttribute('role','status');
    let revision = 0;
    function clear() {
      revision++;
      status.textContent = '';
    }
    async function compare() {
      clear();
      const current = revision;
      const message = await reviewAgentPair(file.files[0],pin.value,pair,row);
      if (current === revision && status.isConnected) status.textContent = message;
    }
    pin.addEventListener('input',clear);
    pin.addEventListener('keydown',e => {
      if (e.key === 'Enter' && !e.isComposing) compare();
    });
    file.addEventListener('change',compare);
    return box('u-card',label,file,button('에이전트 비교 결과 선택',() => file.click()),
      button('분석 결과 대조',compare),status);
  }

  function describeObservation(t) {
    return t ? '구간 ' + t.spanCount + '개 · ' + t.startUnixNano + ' ~ ' +
      t.endUnixNano + ' (Unix 나노초)' : '미관측';
  }

  function sourceText(name,data) {
    return name + ' 출처 · 파일 ' + data.digest + ' · 소스 ' +
      data.stored.sourceSha256 + ' · 로그 ' + data.stored.logSha256;
  }

  function distinctRequestLines({first,second}, left, right) {
    if (!first.stored.traces.length || !second.stored.traces.length)
      return ['한쪽 또는 양쪽에 관측된 요청이 없어 별도 표본을 고를 수 없습니다.'];
    const a = first.stored.traces.find(t => t.traceSha256 === left);
    const b = second.stored.traces.find(t => t.traceSha256 === right);
    if (!a || !b) return ['각 파일에서 요청을 하나씩 선택하세요.'];
    if (left === right) return ['같은 요청입니다. 다른 요청을 선택하세요.'];
    const lines = (name,data,t) => [
      name + (data.stored.status === 'partial' ? ' (부분 수집)' : '') + ' · 요청 ' + t.traceSha256,
      describeObservation(t), sourceText(name,data)
    ];
    return ['서로 다른 요청의 관측 기록 · 빌드 ' + first.stored.buildSha256,
      ...lines('첫 파일',first,a), ...lines('재수집본',second,b)];
  }

  function distinctRequestPanel(pair) {
    const panel = node('fieldset');
    panel.append(node('legend',null,'서로 다른 요청 검토'));
    const output = box('u-muted');
    output.setAttribute('role','status');
    const controls = [];
    function update() {
      const lines = distinctRequestLines(pair,...controls.map(c => c.value));
      output.replaceChildren(...lines.map(line => node('p',null,line)));
    }
    if (pair.first.stored.traces.length && pair.second.stored.traces.length) {
      for (const [name,data] of [['첫 파일',pair.first],['재수집본',pair.second]]) {
        const label = node('label',null,name + ' 요청 ');
        const select = node('select');
        select.style.maxWidth = '100%';
        select.append(new Option('요청 선택',''));
        for (const t of data.stored.traces)
          select.append(new Option(t.traceSha256,t.traceSha256));
        select.addEventListener('change',update);
        controls.push(select);
        label.append(select);
        panel.append(label);
      }
    }
    panel.style.minWidth = '0';
    panel.append(output);
    update();
    return panel;
  }

  function renderJoinPair(result, pair, target, save) {
    const {first,second,rows} = pair;
    result.append(muted((first.origin === 'recorded' ? '기록 자료' : '합성 자료') +
      ' · 관측 구간 수와 시작·종료 시각만 비교합니다. 한쪽에서 관측되지 않아도 삭제를 뜻하지 않습니다.'));
    result.append(distinctRequestPanel(pair));
    let activePanel;
    for (const row of rows) {
      const {id,before,after,label} = row;
      const detail = node('details');
      detail.append(node('summary',null,label + ' · 요청 ' + id),
        muted('첫 파일 · ' + describeObservation(before)),muted('재수집본 · ' + describeObservation(after)),
        muted('빌드 ' + first.stored.buildSha256),muted(sourceText('첫 파일',first)),muted(sourceText('재수집본',second)),
        button('이 요청의 비교 기록 내려받기',async () => {
          const record = await pairRecord(pair,id);
          if (detail.isConnected) save(record);
        }));
      detail.append(button('에이전트 결과 확인',() => {
        activePanel?.remove();
        activePanel = agentPairPanel(pair,row);
        detail.append(activePanel);
        activePanel.querySelector('input').focus();
      }));
      detail.addEventListener('toggle',() => {
        if (activePanel && detail.open !== detail.contains(activePanel)) activePanel.remove();
      });
      result.append(detail);
      if (id === target) {
        detail.open = true;
        detail.firstElementChild.focus();
      }
    }
  }

  function bindFlowInputs({file,pairFile,pairPin,handoff,receipt,recoveryFile,recoveryPin,recoveryVerify,restart,
                          pin,refreshPin,environment,status,result,panel,download}, render,
                          save = downloadRecord) {
    let revision = 0;
    let selected, record, reference, other, comparison;
    // undefined leaves ordinary verification available; null means recovery is waiting for a file.
    let recoveryReference;
    const coverageLabels = {full:'전체',partial:'부분',unknown:'미확인'};
    if (download) {
      download.disabled = true;
      download.addEventListener('click',() => {
        if (record && panel.isConnected) save(record);
      });
    }
    function reset() {
      revision++;
      record = undefined;
      if (download) download.disabled = true;
      result.replaceChildren();
      const missingInput = reference === null ? '검증 기록을 선택하거나 조사 초기화 후 파일만 검증하세요.' :
        !selected ? '근거 파일을 선택하세요.' :
        !digestValid(pin.value) ? '파일을 선택했습니다. 별도로 받은 64자리 소문자 SHA-256 지문을 입력하세요.' :
        refreshPin.value && !digestValid(refreshPin.value) ? '갱신 지문을 확인하거나 비워 두세요.' :
        '';
      if (missingInput || recoveryReference === undefined) {
        status.textContent = (reference ? '참고용 검증 기록 선택됨 · ' : '') +
          (missingInput || '파일을 선택했습니다. 근거 검증을 누르세요.');
        return !missingInput;
      }
      if (!recoveryReference) {
        status.textContent = '대조할 복구 기록을 선택하세요.';
        return false;
      }
      if (!digestValid(recoveryPin.value)) {
        status.textContent = '별도로 받은 복구 기록의 SHA-256 지문을 소문자 16진수 64자리로 입력하세요.';
        return false;
      }
      status.textContent = '복구 기록을 선택했습니다. 복구 지문 대조를 누르세요.';
      return true;
    }
    async function verify() {
      if (recoveryReference !== undefined) {
        reset();
        return;
      }
      return verifyInputs(false);
    }
    async function verifyInputs(recovering) {
      if (!reset()) return;
      const pairing = other || pairPin?.value || comparison;
      if (recovering && pairing) {
        status.textContent = '복구 기록은 연결 파일 한 개와 대조합니다. 조사 초기화 후 다시 선택하세요.';
        return;
      }
      if (pairing && (!other || !digestValid(pairPin.value))) {
        status.textContent = '재수집 파일과 별도로 받은 64자리 소문자 SHA-256 지문을 모두 지정하세요.';
        return;
      }
      const current = revision;
      status.textContent = recovering ? '연결 파일과 복구 기록의 지문을 대조하고 있습니다.' :
        '지문과 저장본을 확인하고 있습니다.';
      try {
        const receiptData = reference && await readReceipt(reference);
        if (current !== revision || !panel.isConnected) return;
        if (receiptData && receiptData.fileSha256 !== pin.value)
          throw new FlowInputError('검증 기록과 별도로 받은 파일 지문이 일치하지 않습니다.');
        if (receiptData?.refreshSha256 && receiptData.refreshSha256 !== refreshPin.value)
          throw new FlowInputError('검증 기록과 대조할 갱신 지문을 별도로 받아 확인하세요.');
        const data = await readFlow(selected,pin.value,refreshPin.value || undefined,environment.value.trim());
        if (current !== revision || !panel.isConnected) return;
        const computed = verificationRecord(data);
        const label = coverageLabels[computed.coverage];
        if (receiptData && receiptData.coverage !== computed.coverage)
          throw new FlowInputError('자료 범위 불일치 · 참고 기록 ' + coverageLabels[receiptData.coverage] +
            ' · 파일 재검증 ' + label + '. 기록과 파일을 다시 확인하세요.');
        if (pairing) {
          const second = await readFlow(other,pairPin.value);
          if (current !== revision || !panel.isConnected) return;
          const pair = compareJoinFiles(data,second);
          const target = comparison && await readPairRecord(comparison,pair);
          if (current !== revision || !panel.isConnected) return;
          status.textContent = pair.caption + (target ? ' · 비교 기록의 요청을 열었습니다.' : '');
          renderJoinPair(result,pair,target,save);
          return;
        }
        const recovery = recovering && await checkRecoveryReceipt(recoveryReference,recoveryPin.value,data);
        if (current !== revision || !panel.isConnected) return;
        render(recovery ? {...data,recovery} : data);
        if (download && current === revision) {
          record = computed;
          status.textContent += ' · 파일 검증 성공 · 수집 자료 범위 ' + label;
          if (receiptData) status.textContent += ' · 참고 기록과 파일 지문 및 자료 범위 일치' +
            (receiptData.refreshSha256 ? ' · 기록의 갱신 지문 일치' : ' · 기록에 갱신 지문 없음');
          download.disabled = false;
        }
      } catch (error) {
        if (current !== revision || !panel.isConnected) return;
        if (error instanceof RecoverySelectionError) forgetRecoveryFile();
        result.replaceChildren();
        status.textContent = error instanceof FlowInputError ? error.message :
          error?.message === 'Fingerprint mismatch' ?
          '파일 지문이 일치하지 않습니다. 인계 기록과 파일을 확인한 뒤 다시 검증하세요.' :
          ['NotAllowedError','NotReadableError','SecurityError'].includes(error?.name) ?
          '파일을 읽을 수 없습니다. 읽기 권한을 확인하고 파일을 다시 선택하세요.' :
          '파일을 읽지 못했습니다. 파일 손상이나 내용 오류가 있는지 확인하고 정상 파일과 해당 지문을 다시 받으세요.';
      }
    }
    function verifyRecovery() {
      if (!recoveryReference) {
        status.textContent = '대조할 복구 기록을 선택하세요.';
        return;
      }
      return verifyInputs(true);
    }
    recoveryVerify?.addEventListener('click',verifyRecovery);
    for (const field of [pin,refreshPin,environment,pairPin,recoveryPin].filter(Boolean)) {
      field.addEventListener('input',() => {
        if (field !== recoveryPin || recoveryReference !== undefined) reset();
      });
      field.addEventListener('keydown',event => {
        if (event.key === 'Enter' && !event.isComposing) return field === recoveryPin ? verifyRecovery() : verify();
      });
    }
    handoff?.addEventListener('change',() => {
      comparison = handoff.files[0];
      handoff.value = '';
      return verify();
    });
    pairFile?.addEventListener('change',() => {
      other = pairFile.files[0];
      pairFile.value = '';
      return verify();
    });
    receipt?.addEventListener('change',() => {
      reference = receipt.files[0] || null;
      receipt.value = '';
      return verify();
    });
    receipt?.addEventListener('cancel',() => {
      reference = null;
      reset();
    });
    function forgetRecoveryFile() {
      recoveryReference = null;
      recoveryFile.value = '';
    }
    function clearRecoverySelection() {
      if (recoveryReference === undefined) return;
      forgetRecoveryFile();
      reset();
    }
    recoveryFile?.addEventListener('click',clearRecoverySelection);
    recoveryFile?.addEventListener('cancel',clearRecoverySelection);
    recoveryFile?.addEventListener('change',() => {
      const chosen = recoveryFile.files[0];
      if (!chosen) return clearRecoverySelection();
      recoveryReference = chosen;
      reset();
    });
    restart?.addEventListener('click',() => {
      reference = recoveryReference = undefined;
      selected = other = comparison = undefined;
      if (pairFile) pairFile.value = pairPin.value = '';
      if (recoveryFile) recoveryFile.value = recoveryPin.value = '';
      file.value = pin.value = refreshPin.value = environment.value = '';
      reset();
      pin.focus();
    });
    file.addEventListener('change',() => {
      selected = file.files[0];
      file.value = '';
      return verify();
    });
    return verify;
  }
  function flowPanel() {
    const pin = node('input');
    pin.autocomplete = 'off';
    pin.spellcheck = false;
    pin.size = 24;
    const caption = node('label',null,'인계 기록의 SHA-256 지문 ');
    caption.append(pin);
    const refreshPin = pin.cloneNode();
    const refreshCaption = node('label',null,'갱신 기록의 SHA-256 지문 (선택) ');
    refreshCaption.append(refreshPin);
    const environment = pin.cloneNode();
    environment.style.maxWidth = '100%';
    const scope = node('label',null,'자산·자원 파일의 비교 환경 (선택) ');
    scope.append(environment);
    const file = node('input');
    file.type = 'file';
    file.accept = '.json';
    file.hidden = true;
    const choose = button('근거 파일 선택',() => file.click());
    const receipt = file.cloneNode();
    receipt.accept = 'application/json,.json';
    const chooseReceipt = button('검증 기록 선택',() => receipt.click());
    const status = node('p','u-muted');
    status.id = 'flow-status';
    status.setAttribute('role','status');
    const result = box('u-card');
    result.id = 'flow-result';
    const panel = box('panel u-card',title('요청과 빌드 대조'),
      muted('JSON 파일과 별도로 받은 지문을 어느 순서로든 준비하세요. 파일을 먼저 선택했다면 지문 입력 후 Enter를 누르세요. 연결·갱신 이력, 요청별 자산 참조(최대 50건), 자산 영향, 합성 사건, 자원 변경과 반증 조건을 지원합니다. 최대 512 KiB까지 읽으며 자원 변경과 비교 요청은 각각 최대 200건입니다.'),
      caption,muted('갱신 이력은 별도로 받은 갱신 지문과 대조할 수 있습니다. 비워 두면 파일만 검증합니다.'),
      refreshCaption,scope,
      muted('합성 사건은 50건까지 표시합니다. 자산 영향 파일은 후보 50건, 배포별 근거 20건까지 읽습니다. 식별자와 출처는 문자·숫자·내부 공백과 _ . : @ / - 기호로 최대 96자까지 입력할 수 있습니다.'),
      muted('검증 기록은 참고용입니다. 기록과 근거 파일은 이 브라우저에서만 읽습니다. 기록에 갱신 지문이 있으면 갱신 지문도 별도로 받아 입력하세요. 파일만 검증하려면 조사 초기화 후 근거 파일을 선택하세요.'),
      receipt,chooseReceipt,file,choose,status,result);
    panel.style.overflowWrap = 'anywhere';
    refreshPin.style.maxWidth = pin.style.maxWidth = '100%';
    const restart = node('button','btn','조사 초기화');
    restart.type = 'button';
    const download = node('button','btn','검증 기록 내려받기');
    download.type = 'button';
    const handoff = file.cloneNode();
    handoff.accept = 'application/json';
    const pairFile = file.cloneNode();
    pairFile.accept = '.json,application/json';
    const pairPin = pin.cloneNode();
    pairPin.style.maxWidth = '100%';
    const pairLabel = node('label',null,'재수집 파일의 SHA-256 지문 ');
    pairLabel.append(pairPin);
    const pairChoice = button('재수집 파일 선택',() => pairFile.click());
    file.id = 'flow-join-file';
    pin.id = 'flow-join-pin';
    const recoveryFile = node('input');
    recoveryFile.type = 'file';
    recoveryFile.id = 'flow-recovery-file';
    recoveryFile.style.maxWidth = '100%';
    const recoveryChoice = node('label',null,'복구 기록 파일 ');
    recoveryChoice.append(recoveryFile);
    const recoveryPin = pin.cloneNode();
    recoveryPin.id = 'flow-recovery-pin';
    const recoveryCaption = node('label',null,'별도로 받은 복구 기록의 SHA-256 지문 ');
    recoveryCaption.append(recoveryPin);
    const recoveryInputs = node('details','u-details');
    recoveryInputs.id = 'flow-recovery';
    const recoveryGuide = muted('연결 파일과 복구 기록을 이 브라우저에서 직접 선택하세요. 별도로 받은 복구 기록 지문을 입력한 뒤 복구 지문 대조를 누르세요. 복구 기록은 4 KiB까지 읽습니다.');
    recoveryGuide.id = 'flow-recovery-guide';
    const recoveryDescription = recoveryGuide.id + ' ' + status.id;
    recoveryFile.setAttribute('aria-describedby',recoveryDescription);
    recoveryPin.setAttribute('aria-describedby',recoveryDescription);
    const recoveryVerify = node('button','btn','복구 지문 대조');
    recoveryVerify.type = 'button';
    recoveryVerify.id = 'flow-recovery-verify';
    recoveryInputs.append(node('summary',null,'복구 기록과 대조'),box('u-card',
      recoveryGuide,recoveryCaption,recoveryChoice,recoveryVerify));
    const verify = bindFlowInputs({file,pairFile,pairPin,handoff,receipt,recoveryFile,recoveryPin,recoveryVerify,restart,
      pin,refreshPin,environment,status,result,panel,download},
      ({origin,rows,stored:s,digest,update,verifiedRefresh,impact,timeline,changes,comparisons,assets,recovery}) => {
        if (assets) {
          const {recorded,lines,partial} = assets;
          const state = {matched:'빌드 일치',partial:'부분 수집',mismatch:'빌드 불일치',unresolved:'미확인'};
          status.textContent = '파일 지문 일치 · 실측과 합성 예제는 서로 다른 근거입니다.';
          const actual = node('details'), example = node('details');
          actual.append(node('summary',null,'실측 · 요청 ' + recorded.requests + '건 · ' + state[recorded.status]),
            muted('구간 ' + recorded.spans + '개 · 요청별 지문과 조사 범위가 없어 배포와 자산 연결은 미확인입니다.'),
            muted('연결 파일 지문 ' + recorded.join));
          example.append(node('summary',null,'합성 예제 · 요청 1' + (partial ? ' · 부분 수집' : '')),
            ...lines.map(line => node('p',null,line)));
          if (assets.incident) {
            const detail = node('details');
            detail.append(node('summary',null,assets.incident.caption),
              ...assets.incident.lines.map(line => node('p',null,line)));
            for (const event of assets.incident.events || []) {
              const item = node('details');
              item.append(node('summary',null,event.caption),...event.lines.map(line => node('p',null,line)));
              if (event.workload) {
                const execution = node('details');
                execution.append(node('summary',null,event.workload.caption),
                  ...event.workload.lines.map(line => node('p',null,line)));
                const comparison = event.workload.comparison;
                if (comparison) {
                  const events = node('details');
                  events.append(node('summary',null,comparison.caption),
                    ...comparison.lines.map(line => node('p',null,line)));
                  for (const entry of [comparison.owners,...(comparison.requests || [])]) {
                    if (!entry) continue;
                    const section = node('details');
                    section.append(node('summary',null,entry.caption),
                      ...entry.lines.map(line => node('p',null,line)));
                    if (entry.neighbors) {
                      const asset = node('details');
                      asset.append(node('summary',null,entry.neighbors.caption),
                        ...entry.neighbors.lines.map(line => node('p',null,line)));
                      for (const group of entry.neighbors.groups) {
                        const deployment = node('details');
                        deployment.append(node('summary',null,group.caption),
                          ...group.lines.map(line => node('p',null,line)));
                        for (const build of group.builds || []) {
                          const detail = node('details');
                          detail.append(node('summary',null,build.caption),
                            ...build.lines.map(line => node('p',null,line)));
                          for (const segment of build.segments || []) {
                            const interval = node('details');
                            interval.append(node('summary',null,segment.caption),
                              ...segment.lines.map(line => node('p',null,line)));
                            if (segment.details?.length) {
                              const [title,...rows] = segment.details;
                              if (rows.length) {
                                const requests = node('details');
                                requests.append(node('summary',null,title),...rows.map(line => node('p',null,line)));
                                if (segment.comparison) {
                                  const contact = node('details');
                                  contact.append(node('summary',null,segment.comparison.title),
                                    ...segment.comparison.lines.map(line => node('p',null,line)));
                                  if (segment.comparison.events) {
                                    const {title,lines} = segment.comparison.events;
                                    const events = node('details');
                                    events.append(node('summary',null,title),...lines.map(line => node('p',null,line)));
                                    const inventory = segment.comparison.events.components;
                                    if (inventory) {
                                      const detail = node('details');
                                      detail.append(node('summary',null,inventory.title),
                                        ...inventory.lines.map(line => node('p',null,line)));
                                      if (inventory.impact) {
                                        const {title,lines = [],rows} = inventory.impact;
                                        detail.append(node('p',null,title),...lines.map(line => node('p',null,line)));
                                        for (const row of rows) {
                                          const candidate = node('details');
                                          candidate.append(node('summary',null,row.title),...row.lines.map(line => node('p',null,line)));
                                          if (row.requests) {
                                            const calls = node('details');
                                            calls.append(node('summary',null,row.requests.title),
                                              ...row.requests.lines.map(line => node('p',null,line)));
                                            const segments = row.requests.segments;
                                            if (segments) {
                                              const trace = node('details');
                                              trace.append(node('summary',null,segments.title),
                                                ...segments.lines.map(line => node('p',null,line)));
                                              if (segments.methods) {
                                                const methods = node('details');
                                                methods.append(node('summary',null,segments.methods.title),
                                                  ...segments.methods.lines.map(line => node('p',null,line)));
                                                const callers = segments.methods.callers;
                                                if (callers) {
                                                  const edges = node('details');
                                                  edges.append(node('summary',null,callers.title),
                                                    ...callers.lines.map(line => node('p',null,line)));
                                                  if (callers.sites) attachSiteJump(result,edges,callers.sites);
                                                  methods.append(edges);
                                                }
                                                trace.append(methods);
                                              }
                                              calls.append(trace);
                                            }
                                            candidate.append(calls);
                                          }
                                          detail.append(candidate);
                                        }
                                      }
                                      events.append(detail);
                                    }
                                    contact.append(events);
                                  }
                                  requests.append(contact);
                                }
                                interval.append(requests);
                              } else interval.append(node('p',null,title));
                            }
                            detail.append(interval);
                          }
                          deployment.append(detail);
                        }
                        asset.append(deployment);
                      }
                      section.append(asset);
                    }
                    events.append(section);
                  }
                  execution.append(events);
                }
                item.append(execution);
              }
              detail.append(item);
            }
            example.append(detail);
          }
          if (assets.siteNotice) result.append(muted('합성 예제 · '+assets.siteNotice));
          result.append(actual,example,muted('자산 연결만으로 실제 사용 여부나 장애 원인을 판단할 수 없습니다.'),
            muted('검증한 파일 지문 ' + digest));
          return;
        }
        if (comparisons) {
          status.textContent = '파일 지문 일치 · 요청 표본을 대조합니다. 지연과 원인은 미확인입니다.';
          result.append(comparisonSection(comparisons));
          return;
        }
        if (changes) {
          status.textContent = '자원 변경 · 파일 지문 일치 · 목록 제외만으로 실제 삭제를 판단할 수 없습니다.';
          result.append(...changes.map(changeSection));
          return;
        }
        if (impact) {
          status.textContent = '자산 영향 · 파일 지문 일치 · 실제 장애 여부는 미확인입니다.';
          result.append(impactSection('저장 기록 · 요청 ' + impact.requests + '건 · 구간 ' +
            impact.matchedSpans + '개',impact.actual),impactSection('합성 예제',impact.synthetic));
          if (timeline) result.append(timelineSection(timeline));
          return;
        }
        const labels = {matched:'빌드 일치',partial:'부분 수집',mismatch:'빌드 불일치',unresolved:'일치 여부 미확인'};
        status.textContent = (recovery ? '복구 기록과 일치 · ' : '') + (origin === 'recorded' ? '저장 기록' : '합성 예제') + ' · ' +
          labels[s.status] + ' · 일치 요청 ' + rows.length + '건' +
          (recovery ? ' · 수집본·저장본 지문 일치' : verifiedRefresh ? ' · 갱신 지문 일치' : ' · 파일만 검증');
        if (recovery) {
          const proof = node('details','u-details');
          proof.id = 'flow-recovery-proof';
          proof.append(node('summary',null,'복구 기록과 연결된 지문'),
            muted('복구 기록 지문 ' + recovery.receiptSha256), muted('수집본 지문 ' + recovery.collectionSha256),
            muted('저장본 지문 ' + recovery.storeSha256),
            muted('선택한 두 파일에 적힌 수집본·저장본 지문이 일치합니다. 서버 열람 권한과 배포·자산·사건 연결은 별도 근거로 확인하세요.'));
          result.append(proof);
        }
        if (update) {
          result.append(node('strong',null,'갱신 이력 · ' + update),
            muted('배포 전후의 지연 비교를 유보합니다. 배포 시점을 기준으로 나눈 전후 표본이 없습니다.'));
        }
        if (s.status === 'partial' || s.status === 'unresolved' || s.status === 'mismatch')
          result.append(muted('다른 빌드 구간 ' + s.mismatchedSpans + '개 · 거부한 묶음 ' +
            s.rejectedBatches + '개 · 충돌 구간 ' + s.conflictingSpans + '개'));
        if (!rows.length) result.append(muted('연결할 요청이 없습니다.'));
        rows.forEach(({trace,lines},index) => {
          const detail = node('details');
          detail.append(node('summary',null,'요청 ' + (index+1) + ' · 일치 구간 ' + trace.spanCount + '개'),
            node('p',null,'빌드 일치 · ' + s.buildSha256),...lines.map(line => node('p',null,line)),
            muted('요청 지문 ' + trace.traceSha256),
            muted('시작 시각(UTC) ' + new Date(Number(BigInt(trace.startUnixNano)/1000000n)).toISOString()));
          result.append(detail);
        });
        const proof = node('details');
        proof.append(node('summary',null,'검증한 파일 지문'),muted(digest));
        if (verifiedRefresh) proof.append(muted('갱신 지문 ' + verifiedRefresh));
        result.append(proof);
      });
    choose.after(muted('두 파일 비교(선택) · 위에서 첫 연결 파일을 선택하고 아래에서 재수집한 연결 파일을 지정하세요. 각 파일은 최대 512 KiB, 요청 512건입니다. 요청을 펼쳐 비교 기록을 내려받으세요. 동료는 두 파일과 별도로 받은 지문을 같은 순서로 입력하고 비교 기록을 선택하면 해당 요청을 바로 볼 수 있습니다. 비교 기록은 지문만 담은 참고용이며 작성자를 인증하지 않습니다. 단일 검증으로 돌아가려면 조사를 초기화하세요.'),
      pairFile,pairChoice,pairLabel,handoff,button('비교 기록 선택',() => handoff.click()),
      button('근거 검증',verify),download,restart,
      muted('검증 기록에는 파일 본문 없이 지문과 검증 결과, 수집 자료 범위만 담깁니다. 전체는 파일에 담긴 요청 구간 기준입니다.'),
      recoveryInputs);
    return panel;
  }
  async function show(reset = false) {
    const rev = next();
    const hash = location.hash.slice(1);
    page = hash === 'source-remote' ? 'source' : Object.hasOwn(pages,hash) ? hash : 'overview';
    const [, name, eyebrow, description] = pages[page];
    const buildPage = page === 'services';
    document.title = 'JJAM-TONG · ' + name;
    $('platformTitle').textContent = $('platformCrumb').textContent = name;
    $('platformDescription').textContent = description;
    $('platformEyebrow').textContent = eyebrow;
    $('liveWorkspace').hidden = $('connectionBanner').hidden = !buildPage;
    host.hidden = buildPage;
    refresh.hidden = buildPage;
    $('pageDataMode').textContent = buildPage ? $('modeBadge').textContent : '로컬 · 읽기 전용';
    for (const b of document.querySelectorAll('nav [data-page]')) {
      b.classList.toggle('active',b.dataset.page === page);
      if (b.dataset.page === page) b.setAttribute('aria-current','page');
      else b.removeAttribute('aria-current');
    }
    if (page === 'flow') {
      forget();
      host.replaceChildren(flowPanel());
      return;
    }
    if (buildPage) {
      host.replaceChildren();
      return;
    }
    host.replaceChildren(muted('연결 상태를 확인하고 있습니다.'));
    if (page === 'infra') {
      host.replaceChildren(box('panel u-card',badge('연결 전'),title('배포 자원 미연결'),
        muted('소스만으로 실제 배포 환경과 자산을 확정할 수 없습니다. 연결한 자원 수는 미확인입니다.')));
      return;
    }
    if (reset) forget();
    if (['overview','automation','connectors'].includes(page)) {
      const latest = await read('activity').catch(() => null);
      if (rev !== epoch) return;
      activity = latest;
    }
    if (page === 'automation') { host.replaceChildren(showActivity()); return; }
    try {
      const data = await read('summary', hash === 'source-remote' ? {source:'remote'} : {});
      if (rev !== epoch) return;
      if (summary?.generation !== data.generation) forget();
      summary = data;
      if (page === 'source') {
        const visit = restore(reset ? null : history.state, summary);
        Object.assign(state, visit.list);
        selection = visit.selection;
        remember(false);
        return catalog();
      }
      if (page === 'sre') { host.replaceChildren(metrics(),health()); warnIfPartial(); return; }
      if (page === 'connectors') {
        host.replaceChildren(box('u-grid',summaryCard(),buildPanel()),showActivity()); warnIfPartial(); return;
      }
      host.replaceChildren(metrics(),box('u-grid',summaryCard(),showActivity()),box('u-grid',health(),buildPanel()));
      warnIfPartial();
    } catch (e) {
      if (rev === epoch) fail(e.message,buildPanel());
    }
  }
  function feedMessage() {
    const states = {WATCHING:'로그 연결됨 · 화면을 보는 동안 4초마다 확인', INCOMPLETE_LINE:'기록 작성 중',
      CATCHING_UP:'새 기록 읽는 중', LIMIT:'입력 한도 도달 · 수집 중단', FILE_CHANGED:'로그 교체 · 재연결 필요',
      UNAVAILABLE:'실시간 수집 확인 불가'};
    return (states[feed?.status] || '수집 상태 미확인') + (feed?.rejected ? ' · 제외 ' + feed.rejected + '건' : '');
  }
  function paintFeed() {
    $('modeBadge').textContent = $('welcomeMode').textContent = !builds ? '출처 미확인' :
      !feed ? '저장된 분석본' : feed.status === 'WATCHING' && !feed.rejected ? '로그 연결됨' : '수집 상태 확인';
    $('sourceBadge').textContent = buildSummary() + ' · ' + (feed ? feedMessage() : '서버를 시작할 때 읽은 자료입니다.');
    host.querySelector('.u-builds')?.replaceWith(buildPanel());
    if (page === 'services') $('pageDataMode').textContent = $('modeBadge').textContent;
  }
  document.addEventListener('evidence-context',({detail}) => {
    builds = detail?.mode === 'local-read-only' ? detail.buildEvidence : null;
    feed = detail?.live;
    linked = detail?.linkedSource;
    paintFeed();
    clearTimeout(poll);
    if (feed) poll = setTimeout(refreshFeed, 4000);
  });
  async function refreshFeed() {
    if (!feed) return;
    try {
      if (document.hidden || !['overview','services','source','connectors'].includes(page)) return;
      const response = await fetch('/api/context');
      if (!response.ok || response.headers.get('X-JJAM-TONG-Evidence-Mode') !== 'local-read-only')
        throw new Error();
      const data = await response.json();
      if (!feed) return;
      if (!data.live || data.linkedSource !== linked) { location.reload(); return; }
      const changed = data.live.revision !== feed.revision;
      const redraw = changed || data.live.status !== feed.status || data.live.rejected !== feed.rejected;
      feed = data.live;
      builds = data.buildEvidence;
      if (redraw) {
        paintFeed();
        if (changed) document.dispatchEvent(new CustomEvent('live-traces-changed'));
        await reloadRuntime?.();
      }
    } catch {
      if (feed && feed.status !== 'UNAVAILABLE') {
        feed = {...feed, status:'UNAVAILABLE'};
        paintFeed();
        const section = host.querySelector('.u-runtime');
        if (section) section.replaceChildren(muted(feedMessage()));
      }
    } finally {
      if (feed) poll = setTimeout(refreshFeed, 4000);
    }
  }
  // A traversal across fragments also fires hashchange after popstate.
  let lastHash = location.hash;
  function navigate() {
    lastHash = location.hash;
    if (location.hash === '#main') return;
    show();
    $('platformTitle').focus({preventScroll:true});
    window.scrollTo(0,0);
  }
  window.addEventListener('popstate', navigate);
  window.addEventListener('hashchange', () => {
    if (lastHash !== location.hash) navigate();
  });
  show();
})();
