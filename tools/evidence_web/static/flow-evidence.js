/* Validate local evidence and construct the summaries shared by the browser and Node. */
(() => {
  'use strict';
  const flowLimit = 512 * 1024;
  const digestValid = v => typeof v === 'string' && /^[a-f0-9]{64}$/.test(v);
  const countValid = v => Number.isSafeInteger(v) && v >= 0 && v <= flowLimit;
  function requireFlow(ok) {
    if (!ok) throw new Error('Invalid flow');
  }
  function fields(obj, names) {
    requireFlow(obj && !Array.isArray(obj) && typeof obj === 'object' &&
      Object.keys(obj).sort().join(' ') === names && names.split(' ').every(k => Object.hasOwn(obj,k)));
  }
  async function sha256(bytes) {
    const hash = await crypto.subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2,'0')).join('');
  }
  const gaps = {
    observation_mismatch:'관측 빌드 또는 분석 정보 불일치', observation_unknown:'관측 정보 부족',
    identity_mismatch:'요청 또는 실행 범위 불일치', invalid_cutoff:'조회 시점 오류',
    observation_time:'관측 시각 불일치', execution_identity:'실행 식별 정보 부족',
    incomplete_link:'배포 연결 부분 수집', no_link:'배포 연결 없음', declaration_only:'선언만 확인'
  };
  function relationLines(r, origin, history) {
    const {deployment:d, assets:a, events:e, observation:o} = r;
    const recorded = origin === 'recorded';
    fields(r,recorded ? 'assets deployment events missing observation traceSha256' :
      'assets deployment events observation traceSha256');
    if (d.status !== 'match') {
      for (const item of [d,a,e]) fields(item,'reason status');
      if (history && !recorded && d.reason === 'sample_mismatch') {
        requireFlow(o === 'unknown' && [d,a,e].every(item =>
          item.status === 'unknown' && item.reason === 'sample_mismatch'));
        return ['배포 미확인 · 요청 표본 불일치', '자산 미확인', '사건 미확인'];
      }
      requireFlow(a.status === 'unknown' && a.reason === 'unverified_deployment' && e.status === 'unknown');
      if (recorded) {
        requireFlow(o === 'unknown' && d.status === 'unknown' && d.reason === 'missing_scope' &&
          e.reason === 'missing_scope' && JSON.stringify(r.missing) ===
          '["org","environment","service","deployment","resource"]');
        return ['배포 미확인 · 조직·환경·서비스 정보가 없습니다.',
          '자산 미확인 · 배포와 자원 정보가 없습니다.', '사건 미확인 · 조회 범위를 정할 수 없습니다.'];
      }
      const reason = d.reason;
      requireFlow(typeof reason === 'string' && Object.hasOwn(gaps,reason) &&
        d.status === (reason === 'incomplete_link' ? 'partial' : 'unknown') &&
        (['unknown','mismatch'].includes(o) ? reason === 'observation_' + o &&
          e.reason === 'unverified_observation' : o === 'candidate' && !reason.startsWith('observation_m') &&
          reason !== 'observation_unknown' && (e.reason === 'unverified_deployment' ||
            (e.reason === reason && ['identity_mismatch','invalid_cutoff','observation_time'].includes(reason)))));
      return ['배포 미확인 · ' + gaps[reason], '자산 미확인 · 배포 근거 부족', '사건 미확인 · 연결 근거 부족'];
    }
    fields(d,'deploymentSha256 reason status');
    fields(a,'count sharedCount status');
    requireFlow(!recorded && o === 'candidate' && d.reason === null && digestValid(d.deploymentSha256) &&
      countValid(a.count) && countValid(a.sharedCount) && a.sharedCount <= a.count);
    const states = {complete:'확인', partial:'부분 수집', conflict:'충돌', unknown:'미확인'};
    requireFlow(typeof a.status === 'string' && Object.hasOwn(states,a.status) &&
      (a.status === 'partial' || (a.status === 'unknown') === (a.count === 0)));
    let events;
    if (e.status === 'complete') {
      fields(e,'count status');
      requireFlow(countValid(e.count));
      events = '사건 ' + e.count + '건 · 같은 시간대의 기록으로 인과관계는 미확인';
    } else if (e.status === 'restricted') {
      fields(e,'status');
      events = '사건 조회 권한 제한';
    } else {
      fields(e,'reason status');
      requireFlow(e.status === 'partial' && ['gap','delayed','timeout','invalid_origin','ambiguous_source',
        'replica_conflict'].includes(e.reason));
      const reasons = {gap:'수집 공백',delayed:'수집 지연',timeout:'조회 시간 초과',
        invalid_origin:'출처 정보 오류',ambiguous_source:'출처 불명확',replica_conflict:'복제본 간 충돌'};
      events = '사건 부분 수집 · ' + reasons[e.reason] + ' · 전체 건수 미확인';
    }
    return ['배포 일치 · ' + d.deploymentSha256, '자산 ' + states[a.status] +
      (a.status === 'unknown' ? '' : ' · ' + a.count + '개 중 공유 ' + a.sharedCount + '개'), events];
  }
  const canonical = obj => JSON.stringify(obj, (_,v) => v && typeof v === 'object' && !Array.isArray(v)
      ? Object.fromEntries(Object.keys(v).sort().map(k => [k,v[k]])) : v);
  const fingerprint = value => sha256(new TextEncoder().encode(canonical(value)));
  async function checkHistory(doc, s) {
    const {history,refreshSha256} = doc.evidence;
    fields(history,'analysisSha256 refresh sampleSha256');
    const {analysisSha256,refresh:r,sampleSha256} = history;
    fields(r,'collection comparison currentCount delta missing previousBuildSha256 previousCount status');
    const {previousBuildSha256,previousCount,currentCount,status,delta} = r;
    requireFlow([analysisSha256,refreshSha256,previousBuildSha256].every(digestValid) &&
      countValid(previousCount) && previousCount >= 1 && previousCount <= 512 &&
      currentCount === s.traces.length && r.comparison === 'unknown' &&
      canonical(r.missing) === '["deployment","beforeAfterSamples"]');
    const pin = (previous,evidence) => fingerprint({schema:doc.schema,stage:doc.stage,previous,evidence});
    requireFlow(await pin(analysisSha256,r) === refreshSha256 &&
      await pin(refreshSha256,history) === doc.previous);
    const ordered = [...s.traces].sort((a,b) => a.traceSha256 < b.traceSha256 ? -1 : 1);
    requireFlow(sampleSha256 === (currentCount ? await fingerprint([s.buildSha256,ordered]) : null));
    if (previousBuildSha256 !== s.buildSha256) {
      requireFlow(status === 'different-build' && delta === null);
      return '이전 빌드와 다름';
    }
    if (s.status !== 'matched') {
      requireFlow(status === s.status && delta === null);
      return '갱신 전후의 요청 변화를 확인할 수 없습니다.';
    }
    fields(delta,'added changed removed');
    const observed = new Set(s.traces.map(t => t.traceSha256));
    for (const refs of Object.values(delta)) {
      requireFlow(Array.isArray(refs) && refs.every((v,i) => digestValid(v) && (!i || refs[i-1] < v)));
    }
    const {added,removed,changed} = delta;
    const fresh = new Set(added);
    requireFlow(added.every(v => observed.has(v)) && removed.every(v => !observed.has(v)) &&
      changed.every(v => observed.has(v) && !fresh.has(v)) &&
      currentCount === previousCount + added.length - removed.length);
    if (status === 'reused') {
      requireFlow(!added.length && !removed.length && !changed.length);
      return '기존 요청 재사용 · 새 표본 없음';
    }
    requireFlow(status === 'recollected');
    return '다시 수집 · 추가 ' + added.length + '건 · 변경 ' + changed.length + '건 · 제외 ' + removed.length + '건';
  }
  const id = v => typeof v === 'string' && v.trim() === v &&
      /^[\p{L}\p{N}_.:@/ -]{1,96}$/u.test(v);
  function changeSet(data,environment) {
    const {status,changes,organization,service,validAt,knownAt} = data;
    requireFlow(Array.isArray(changes) && changes.length <= 200);
    if (status !== 'complete') {
      fields(data,'changes reason status');
      requireFlow(!changes.length && ['partial','restricted','unknown','mismatch'].includes(status));
      return {status};
    }
    fields(data,'changes environment knownAt organization service status validAt');
    requireFlow([organization,data.environment,service].every(id) &&
      [validAt,knownAt].every(a => Array.isArray(a) && a.length === 2 && a.every(Number.isSafeInteger)) &&
      validAt[0] < validAt[1] && knownAt[0] <= knownAt[1] && validAt.every((v,i) => v <= knownAt[i]));
    const seen = [new Set(),new Set()];
    function side(row,i) {
      if (row === null) return null;
      const {resource,build,deployment,slot,source,collectedAt,related} = row;
      fields(row,'build collectedAt deployment ' + (related ? 'related ' : '') + 'resource slot source');
      requireFlow(Array.isArray(resource) && resource.length === 3 &&
        [...resource,build,deployment,slot,source].every(id) &&
        Number.isSafeInteger(collectedAt) && collectedAt <= knownAt[i] &&
        !seen[i].has(slot) && !seen[i].has(canonical(resource)));
      seen[i].add(slot);
      seen[i].add(canonical(resource));
      if (!related) return row;
      fields(related,'impact request');
      const {request:r,impact:a} = related;
      fields(r,'build deployment environment knownAt organization reference resource service source validAt');
      checkImpact(a);
      const matches = x => x.organization === organization && x.environment === data.environment &&
        canonical(x.resource) === canonical(resource) && x.validAt === validAt[i] && x.knownAt === knownAt[i];
      if (a.status === 'restricted') return {...row,related:null,gap:'조회 제한'};
      if (!matches(r) || !matches(a) || r.service !== service || r.build !== build ||
          r.deployment !== deployment || !id(r.reference) || !id(r.source) ||
          !a.candidates.some(c => c.service === service && c.deployment === deployment))
        return {...row,related:null,gap:'연결 근거 불일치'};
      return row;
    }
    const rows = changes.map((change,index) => {
      fields(change,'after before kind reference');
      const {reference,kind} = change;
      const before = side(change.before,0), after = side(change.after,1);
      requireFlow(reference === 'R'+(index+1) && (before || after));
      const expected = !before ? 'created' : !after ? 'deleted' :
        canonical(before.resource) !== canonical(after.resource) ? (before.slot === after.slot ? 'replaced' : null) :
        before.slot !== after.slot || before.deployment !== after.deployment ? 'moved' :
        before.build !== after.build ? 'build_changed' : null;
      requireFlow(expected && kind === expected);
      return {reference,kind,before,after};
    });
    for (const {before,after,kind} of rows) {
      if (kind === 'created' || kind === 'replaced') requireFlow(!seen[0].has(canonical(after.resource)));
      if (kind === 'deleted' || kind === 'replaced') requireFlow(!seen[1].has(canonical(before.resource)));
    }
    return environment && environment !== data.environment ? {status:'mismatch'} : {...data,changes:rows};
  }
  function checkImpact(impact) {
    const {status,reason,candidates} = impact;
    requireFlow(Array.isArray(candidates) && candidates.length <= 50);
    if (status === 'restricted' || (status === 'unknown' &&
        ['missing_scope','missing_time','missing_inventory'].includes(reason))) {
      fields(impact,status === 'restricted' ? 'candidates status' : 'candidates reason status');
      requireFlow(!candidates.length);
      return;
    }
    const partial = status === 'partial';
    fields(impact,'assetOwners candidates environment knownAt organization ownerConflict ' +
      (status === 'candidates' ? '' : 'reason ') + 'resource status validAt');
    const {organization,environment,resource,knownAt,validAt,assetOwners} = impact;
    requireFlow(Array.isArray(resource) && resource.length === 3 &&
      [organization,environment,...resource].every(id) && [knownAt,validAt].every(Number.isSafeInteger) &&
      ((partial && reason === 'incomplete_mapping') ||
       (status === 'unknown' && !candidates.length && reason === 'no_matching_link') ||
       (status === 'candidates' && candidates.length > 0)));
    const owners = new Set(), pairs = new Set();
    for (const row of candidates) {
      fields(row,'deployment evidence service serviceOwnerStatus');
      const key = canonical([row.service,row.deployment]);
      requireFlow(!pairs.has(key) && id(row.service) && id(row.deployment) &&
        row.serviceOwnerStatus === 'unknown' && Array.isArray(row.evidence) &&
        row.evidence.length > 0 && row.evidence.length <= 20);
      pairs.add(key);
      for (const link of row.evidence) {
        const {assetOwner,source,kind,validFrom,validUntil,collectedAt} = link;
        const revisions = ['catalogRevision','mappingRevision'].filter(k => Object.hasOwn(link,k));
        fields(link,['assetOwner','collectedAt','kind','source','validFrom','validUntil',...revisions].sort().join(' '));
        requireFlow((partial || revisions.length !== 1) && revisions.every(k => id(link[k])) &&
          (id(assetOwner) || (partial && assetOwner === null)) && id(source) &&
          ['declared','observed'].includes(kind) && [validFrom,validUntil,collectedAt].every(Number.isSafeInteger) &&
          validFrom <= validAt && validAt < validUntil && collectedAt <= knownAt);
        if (assetOwner !== null) owners.add(assetOwner);
      }
    }
    requireFlow(Array.isArray(assetOwners) && assetOwners.length === owners.size &&
      new Set(assetOwners).size === owners.size && assetOwners.every(v => owners.has(v)) &&
      impact.ownerConflict === (owners.size > 1));
  }
  function readImpact(evidence,environment) {
    fields(evidence,'actual synthetic');
    const {actual,synthetic} = evidence;
    fields(actual,'impact matchedSpans requests sampleSha256');
    fields(synthetic,'impact');
    requireFlow(countValid(actual.requests) && countValid(actual.matchedSpans) &&
      actual.requests <= actual.matchedSpans && (actual.requests ? digestValid(actual.sampleSha256) :
        actual.sampleSha256 === null && !actual.matchedSpans));
    function view(impact) {
      checkImpact(impact);
      return environment && impact.environment && environment !== impact.environment ?
        {status:'mismatch'} : impact;
    }
    return {requests:actual.requests,matchedSpans:actual.matchedSpans,
      actual:view(actual.impact),synthetic:view(synthetic.impact)};
  }
  function readTimeline(evidence,environment) {
    fields(evidence,'actual synthetic');
    const {actual,synthetic} = evidence;
    fields(actual,'impact matchedSpans requests sampleSha256 timeline');
    fields(synthetic,'controls deploymentSource impact timeline');
    const {timeline:recorded,...sample} = actual;
    const {timeline:t,controls,impact:asset} = synthetic;
    const impact = readImpact({actual:sample,synthetic:{impact:asset}},environment);
    fields(recorded,'status');
    requireFlow(recorded.status === 'mapping_unknown' && actual.impact.status === 'unknown' &&
      synthetic.deploymentSource === 'synthetic' && asset.status === 'candidates');
    fields(controls,'empty gap otherEnvironment restricted');
    fields(controls.gap,'reason status');
    fields(controls.otherEnvironment,'status');
    fields(controls.restricted,'status');
    requireFlow(controls.gap.status === 'partial' && controls.gap.reason === 'gap' &&
      controls.restricted.status === 'restricted' && controls.otherEnvironment.status === 'mapping_unknown');
    const header = 'count deployedAt deployment end environment events knownAt organization resource service start status';
    fields(t,header);
    fields(controls.empty,header);
    requireFlow(canonical(controls.empty) === canonical({...t,status:'complete',count:0,events:[]}));
    const {start,end,deployedAt,knownAt,events} = t;
    requireFlow(t.organization === asset.organization && t.environment === asset.environment &&
      canonical(t.resource) === canonical(asset.resource) && deployedAt === asset.validAt &&
      asset.candidates.some(r => r.service === t.service && r.deployment === t.deployment) &&
      [start,end,deployedAt,knownAt].every(Number.isSafeInteger) && start <= deployedAt &&
      deployedAt < end && knownAt >= Math.max(deployedAt,asset.knownAt) &&
      t.status === 'complete' && Array.isArray(events) && events.length <= 50 && t.count === events.length);
    const phase = at => at < deployedAt ? 'before' : at === deployedAt ? 'at' : 'after';
    const refs = new Set();
    for (const row of events) {
      fields(row,'delaySeconds knownAt knownPhase occurredAt occurredPhase reference source');
      const {occurredAt:o,knownAt:k,reference} = row;
      requireFlow(row.source === 'synthetic' && typeof reference === 'string' &&
        /^[a-zA-Z0-9_.-]{1,96}$/.test(reference) && !refs.has(reference) &&
        [o,k,row.delaySeconds].every(Number.isSafeInteger) && start <= o && o < end &&
        o <= k && k <= knownAt && row.delaySeconds === k-o &&
        row.occurredPhase === phase(o) && row.knownPhase === phase(k));
      refs.add(reference);
    }
    if (impact.synthetic.status === 'mismatch') return {impact};
    return {impact,timeline:t};
  }
  function orderedEvents(events,byKnown) {
    const key = byKnown ? 'knownAt' : 'occurredAt';
    return [...events].sort((a,b) => a[key]-b[key]);
  }
  function comparisonLines(row, origin) {
    if (row.status === 'restricted') {
      fields(row,'status');
      return ['접근 제한'];
    }
    if (row.status === 'unknown' || row.status === 'mismatch') {
      fields(row,'reason status');
      if (row.status === 'unknown') {
        requireFlow(row.reason === 'missing_link');
        return ['요청과 배포의 연결 근거가 부족합니다.'];
      }
      requireFlow(['scope','selection','candidate','conflicting_evidence','input','shared_request'].includes(row.reason));
      return ['비교 조건이 일치하지 않습니다.'];
    }
    fields(row,'cause deployments minimum origin reason reference samples status');
    const {samples,deployments,minimum,reference} = row;
    requireFlow(row.origin === origin && row.cause === 'unknown' && id(reference) &&
      Number.isInteger(minimum) && minimum >= 1 && minimum <= 100);
    fields(samples,'after before');
    const lines = [];
    const seen = new Set();
    const phases = [];
    let count = Infinity;
    for (const phase of ['before','after']) {
      const group = samples[phase];
      requireFlow(group && typeof group === 'object' && !Array.isArray(group));
      const entries = Object.entries(group);
      count = Math.min(count,entries.length);
      if (!entries.length) continue;
      phases.push(phase);
      requireFlow(id(deployments[phase]));
      lines.push((phase === 'before' ? '변경 전' : '변경 후') + ' · 배포 ' + deployments[phase]);
      for (const [request,source] of entries) {
        requireFlow(id(request) && id(source) && !seen.has(request) && seen.size < 200);
        seen.add(request);
        lines.push('요청 ' + request + ' · 출처 ' + source);
      }
    }
    requireFlow(deployments && typeof deployments === 'object' && !Array.isArray(deployments) &&
      Object.keys(deployments).length === phases.length);
    const ready = count >= minimum;
    requireFlow(row.status === (ready ? 'ready' : 'insufficient') &&
      row.reason === (ready ? 'threshold_met' : count ? 'too_few' : 'empty_phase'));
    const outcome = ready ? '비교 가능' : count ? '표본 부족' : '표본이 없는 구간이 있습니다.';
    return [reference + ' · 전후 각각 최소 ' + minimum + '건 · ' + outcome, ...(ready ? lines : [])];
  }
  function comparisonChoices(e) {
    fields(e,'actual comparison controls parallel screenInput synthetic syntheticControl');
    requireFlow(digestValid(e.screenInput));
    fields(e.controls,'access build empty environment');
    const choices = [
      ['저장 기록',e.actual,'actual'],['합성 예제',e.synthetic,'synthetic'],
      ['기존 합성 대조군',e.syntheticControl,'syntheticControl'],
      ['합성 전후 비교',e.comparison,'syntheticControl']
    ];
    for (const [key,name,status] of [['empty','빈 구간','insufficient'],['build','빌드','mismatch'],
      ['environment','환경','mismatch'],['access','접근 권한','restricted']]) {
      requireFlow(e.controls[key].status === status);
      choices.push(['합성 대조 · ' + name,e.controls[key],'syntheticControl']);
    }
    requireFlow(e.controls.empty.reason === 'empty_phase');
    return choices.map(([name,row,origin]) => ({name,lines:comparisonLines(row,origin)}));
  }

  const api = Object.freeze({
    flowLimit, digestValid, countValid, requireFlow, fields, sha256, gaps, relationLines,
    canonical, fingerprint, checkHistory, id, changeSet, readImpact, readTimeline, orderedEvents,
    comparisonChoices
  });
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else globalThis.JjamFlowEvidence = api;
})();
