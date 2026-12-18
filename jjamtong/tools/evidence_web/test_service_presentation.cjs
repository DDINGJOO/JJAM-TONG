const assert = require('node:assert/strict');
const {metadata, view, endpointInventoryStatus, evidenceState, collectionHealth, initialEndpointSelection, traceIntegrityView, integrityRequestState} = require('./static/service-presentation.js');
const route = (id, role) => ({id, path: '/' + id, ...(role ? {apiPresentation: {role, provenance: {source: 'operator'}}} : {})});
const input = [route('first', 'management'), route('second'), route('third', 'business'), route('fourth', 'internal')];
const original = JSON.stringify(input);
assert.deepEqual(view(input).shown.map(x => x.id), ['third', 'second', 'fourth', 'first']);
assert.equal(JSON.stringify(input), original, 'human ordering must not mutate raw inventory');
assert.deepEqual(view(input).counts, {business: 1, management: 1, internal: 1, unknown: 1});
assert.deepEqual(view(input, 'business').shown.map(x => x.id), ['third']);
assert.equal(view(input, 'business').hidden, 3);
assert.deepEqual(view([route('_business'), route('api-admin')]).shown.map(x => x.id), ['_business', 'api-admin']);
assert.equal(metadata(route('business', 'invalid')).role, 'unknown');
assert.equal(metadata(route('business')).provenance.state, 'NOT_CONFIGURED');
assert.equal(view([], 'business').role, 'business', 'empty page retains chosen filter');
assert.equal(view(input, 'invalid').role, 'all');
const paged = Array.from({length: 81}, (_, index) => route('endpoint-' + (index + 1), index === 80 ? 'management' : 'business'));
const firstPageManagement = endpointInventoryStatus(paged.slice(0, 80), {rawTotal: 81, role: 'management', hasMore: true});
assert.deepEqual(firstPageManagement.roleCounts, {business: 80, management: 0, internal: 0, unknown: 0}, 'role counts are scoped to loaded inventory');
assert.equal(firstPageManagement.scope, 'LOADED_ITEMS');
assert.equal(firstPageManagement.loadedCount, 80);
assert.equal(firstPageManagement.visibleCount, 0);
assert.equal(firstPageManagement.emptyFilter, true);
assert.equal(firstPageManagement.hasMore, true, 'more remains available when the selected role has no rows on this loaded page');
assert.match(firstPageManagement.message, /전체 API 81개 중 현재 80개를 불러왔습니다/);
assert.match(firstPageManagement.message, /현재 불러온 범위에는 management API가 없습니다/);
assert.match(firstPageManagement.message, /더 보기를 사용하면 다음 페이지를 확인합니다/);
const allPagesManagement = endpointInventoryStatus(paged, {rawTotal: 81, role: 'management', hasMore: false});
assert.equal(allPagesManagement.loadedCount, 81);
assert.equal(allPagesManagement.visibleCount, 1);
assert.equal(allPagesManagement.roleCounts.management, 1);
assert.deepEqual(allPagesManagement.shown.map(x => x.id), ['endpoint-81'], 'later-page role rows remain selectable in stable presentation order');
assert.equal(allPagesManagement.hasMore, false);
assert.match(allPagesManagement.message, /전체 API 81개/);
const unknownPaged = endpointInventoryStatus([route('known', 'business'), route('missing')], {rawTotal: 2, hasMore: false});
assert.equal(unknownPaged.roleCounts.unknown, 1, 'unknown metadata remains in loaded role counts');
assert.equal(evidenceState(['NOT_CONFIGURED', 'NOT_CONFIGURED']), 'not-configured');
assert.equal(evidenceState(['MATCHED', 'NOT_CONFIGURED']), 'available');
for (const status of ['PARTIAL', 'UNRESOLVED', 'MISMATCH', 'RESTRICTED', 'FAILED']) {
  assert.equal(evidenceState(['NOT_CONFIGURED', status]), 'attention');
}
assert.equal(evidenceState([]), 'unknown');
const uncertain = collectionHealth({status: 'RECENT', modules: [{module: 'ledger', coverage: 'PARTIAL',
  integrity: {status: 'UNVERIFIED', priorObservationUntil: null}, reader: {status: 'DECLARED', contract: 'docker-resource-jsonl.v2'}}]});
assert.match(uncertain.text, /수집기 응답 확인/);
assert.match(uncertain.text, /과거 입력 무결성 미확인 1개 모듈/);
assert.equal(uncertain.warning, true, 'current heartbeat cannot erase historical uncertainty');
assert.match(uncertain.details[0].text, /영향 시작 미확인/);
assert.match(uncertain.details[0].text, /이전 관측 커서 미확인/);
assert.match(uncertain.details[0].text, /선언된 출처/);
assert.match(uncertain.details[0].text, /출처 인증 별도 확인 필요/);
const classifiedFailure = collectionHealth({status: 'STALE', modules: [{module: 'independent-worker', health: 'STALE', lastStatus: 'FAILED',
  failureReason: 'SOURCE_CONTAINER_UNAVAILABLE', integrity: {status: 'UNKNOWN'}}]});
assert.match(classifiedFailure.details[0].text, /현재 health 수집기 응답 지연·중단 가능/);
assert.match(classifiedFailure.details[0].text, /마지막 수집 단계 실패/);
assert.match(classifiedFailure.details[0].text, /구성된 원본 컨테이너를 사용할 수 없음/);
assert.doesNotMatch(classifiedFailure.details[0].text, /recovery|restart|independent-worker/);
const unknownFailure = collectionHealth({status: 'FAILED', modules: [{module: 'unrelated-module', health: 'FAILED', lastStatus: 'FAILED',
  failureReason: 'DATABASE_SECRET:token-value', integrity: {status: 'UNKNOWN'}}]});
assert.match(unknownFailure.details[0].text, /분류되지 않은 수집 실패/);
assert.doesNotMatch(unknownFailure.details[0].text, /DATABASE_SECRET|token-value/);
const oldFailure = collectionHealth({status: 'FAILED', modules: [{module: 'old-module', health: 'FAILED', lastStatus: 'FAILED',
  integrity: {status: 'UNKNOWN'}}]});
assert.match(oldFailure.details[0].text, /분류되지 않은 수집 실패/);
const leftoverFailure = collectionHealth({status: 'RECENT', modules: [{module: 'another-module', health: 'RECENT', lastStatus: 'PARTIAL',
  failureReason: 'SOURCE_CONTAINER_UNAVAILABLE', integrity: {status: 'UNKNOWN'}}]});
assert.match(leftoverFailure.details[0].text, /마지막 수집 단계 부분 처리/);
assert.match(leftoverFailure.details[0].text, /실패 원인 해당 없음/);
const untouched = collectionHealth({status: 'RECENT', modules: [{module: 'other', integrity: {status: 'UNKNOWN'}}]});
const measurement = {status: 'NEAR_LIMIT', usedBytes: 9, limitBytes: 10, remainingBytes: 1,
  warningRemainingBytes: 2, observedAt: '2026-12-09T01:00:00Z'};
const retentionRow = {module: 'invoice-emitter', lastStatus: 'CURRENT', health: 'RECENT',
  integrity: {status: 'UNKNOWN'}, retention: measurement};
const nearing = collectionHealth({status: 'RECENT', modules: [retentionRow]});
assert.equal(nearing.warning, true);
assert.match(nearing.text, /보관 한도 확인 1개 모듈/);
assert.match(nearing.details[0].text, /보관 상한 임박 · 9 B \/ 10 B · 남은 1 B/);
assert.match(nearing.details[0].text, /실패 원인 해당 없음/);
const denied = collectionHealth({status: 'FAILED', modules: [{...retentionRow, lastStatus: 'FAILED',
  failureReason: 'RAW_RETENTION_LIMIT'}]});
assert.match(denied.details[0].text, /보관 한도로 쓰기 거부/);
const malformedRetention = collectionHealth({status: 'RECENT', modules: [{...retentionRow,
  retention: {...measurement, remainingBytes: 999, observedAt: 'private-raw-value'}}]});
assert.match(malformedRetention.details[0].text, /보관량 미확인/);
assert.doesNotMatch(malformedRetention.details[0].text, /private-raw-value/);
assert.match(untouched.details[0].text, /독립 검증 없음/);
assert.doesNotMatch(untouched.text, /정상|완료/);
assert.equal(collectionHealth({status: 'RECENT', modules: [{module: 'old-server'}]}).warning, true, 'old API responses remain uncertain');
for (const malformed of [null, undefined, 1, 'bad response', [], {status: 'RECENT'}, {status: 'RECENT', modules: [null, 1, [], 'bad']}]) {
  const health = collectionHealth(malformed);
  assert.match(health.text, /수집 상태 미확인/);
  assert.equal(health.warning, true, 'malformed collection responses stay unknown and visible');
  assert.equal(health.details.length, 0, 'malformed module entries never render');
}
for (const failureReason of ['constructor', 'toString', '__proto__', 1, null]) {
  const health = collectionHealth({status: 'FAILED', modules: [{module: 'safe-module', health: 'FAILED', lastStatus: 'FAILED', failureReason}]});
  assert.match(health.details[0].text, /분류되지 않은 수집 실패/);
  assert.doesNotMatch(health.details[0].text, /function|Object|constructor|toString|__proto__/);
}
const inheritedEnums = Object.create({status: 'RECENT', modules: [Object.create({health: 'RECENT', lastStatus: 'FAILED', failureReason: 'SOURCE_CONTAINER_UNAVAILABLE'})]});
const inheritedHealth = collectionHealth(inheritedEnums);
assert.match(inheritedHealth.text, /수집 상태 미확인/);
assert.equal(inheritedHealth.warning, true, 'inherited API enums are not trusted');
assert.equal(inheritedHealth.details.length, 0, 'inherited module arrays are not trusted');
const inheritedModule = Object.create({health: 'RECENT', lastStatus: 'FAILED', failureReason: 'SOURCE_CONTAINER_UNAVAILABLE'});
const inheritedModuleHealth = collectionHealth({status: 'RECENT', modules: [inheritedModule]});
assert.match(inheritedModuleHealth.details[0].text, /현재 health 수집 상태 미확인/);
assert.match(inheritedModuleHealth.details[0].text, /마지막 수집 단계 미확인/);
assert.match(inheritedModuleHealth.details[0].text, /실패 원인 해당 없음/);
const nonStringEnums = collectionHealth({status: 1, modules: [{module: 'safe-module', health: 1, lastStatus: 1,
  failureReason: 1, integrity: {status: 1}}]});
assert.match(nonStringEnums.text, /수집 상태 미확인/);
assert.equal(nonStringEnums.warning, true);
assert.match(nonStringEnums.details[0].text, /현재 health 수집 상태 미확인/);
assert.match(nonStringEnums.details[0].text, /마지막 수집 단계 미확인/);
const renamed = input.map((x, i) => ({...x, id: 'renamed-' + i, path: '/unrelated/' + i}));
assert.deepEqual(view(renamed).shown.map(x => x.id), ['renamed-2', 'renamed-1', 'renamed-3', 'renamed-0']);
const modules = [
  {...route('command', 'business'), module: 'command', snapshotVersion: 'current'},
  {...route('query', 'business'), module: 'query', snapshotVersion: 'current'},
  {...route('admin', 'management'), module: 'query', snapshotVersion: 'current'}
];
const queryRuntime = {bindings: [{snapshotVersion: 'current', availability: 'LINKED', buildIdentity: {module: 'query'}}]};
assert.equal(initialEndpointSelection(modules, queryRuntime).item.id, 'query', 'a verified matching module wins without service or route-name rules');
assert.equal(initialEndpointSelection(modules, {bindings: [{snapshotVersion: 'current', availability: 'MISMATCH', buildIdentity: {module: 'query'}}]}).item.id, 'command', 'mismatched runtime stays on the explicit presentation default');
assert.equal(initialEndpointSelection(modules, {bindings: [{snapshotVersion: 'baseline', availability: 'LINKED', buildIdentity: {module: 'query'}}]}).item.id, 'command', 'a different snapshot cannot influence current selection');
assert.equal(initialEndpointSelection(modules, queryRuntime, {role: 'management'}).item.id, 'admin', 'the explicit role filter remains stronger than module preference');
const renamedModules = modules.map((item, index) => ({...item, id: 'x-'+index, path: '/other/'+index, module: index === 1 || index === 2 ? 'independent-module' : 'unrelated-module'}));
assert.equal(initialEndpointSelection(renamedModules, {bindings: [{snapshotVersion: 'current', availability: 'LINKED', buildIdentity: {module: 'independent-module'}}]}).item.id, 'x-1', 'selection depends on module metadata, not fixture identifiers');
const traceId = '0123456789abcdef0123456789abcdef';
const integrityReport = {
  id: 'report-a', sha256: 'a'.repeat(64), comparisonVersion: 'trace-integrity-v2', result: 'MISMATCH',
  selection: {kind: 'TRACE_ID', traceId},
  provenance: {original: {tenant: 'tenant-a', sourceId: 'source-a', snapshot: {runId: 'run-a', indexSha256: 'b'.repeat(64)}, generation: 'g1', window: {from:'2026-01-01T00:00:00Z',to:'2026-01-01T01:00:00Z'}}, candidate: {tenant: 'tenant-a', sourceId: 'source-a', snapshot: {runId: 'run-a', indexSha256: 'b'.repeat(64)}, generation: 'g2', window: {from:'2026-01-01T00:00:00Z',to:'2026-01-01T01:00:00Z'}}},
  inputs: {original:{contentSha256:'c'.repeat(64),observedBytes:42,contentComplete:true},candidate:{contentSha256:'d'.repeat(64),observedBytes:43,contentComplete:true}},
  counts: {missing: 1, added: 2, changed: 3, duplicateCountChanged: 0}, selectedSpanCounts: {original: 4, candidate: 5}, reasons: []
};
const integrityResponse = {schema: 'jjamtong.trace-integrity-query.v1', status: 'AVAILABLE', selectedTraceId: traceId,
  scope: {tenant: 'tenant-a', sourceId: 'source-a', snapshot: {runId: 'run-a', indexSha256: 'b'.repeat(64)}}, reports: [integrityReport],
  policy:{mode:'READ_ONLY_COMPARISON',automaticAdoption:false,originalsPreserved:true,historicalIntegrity:'UNVERIFIED',sourceAuthentication:'NOT_INDEPENDENTLY_AUTHENTICATED'}};
assert.equal(traceIntegrityView(integrityResponse, traceId).valid, true, 'structured comparison result is safe to present');
assert.equal(traceIntegrityView({...integrityResponse, selectedTraceId: 'different'}, traceId).valid, false, 'another selected Trace never supplies a result');
assert.equal(traceIntegrityView({...integrityResponse, reports: [{...integrityReport, result: 'MATCHED'}]}, traceId).valid, false, 'a raw matched-looking string is not a comparison result');
assert.equal(traceIntegrityView({...integrityResponse, reports: [{...integrityReport, counts: {...integrityReport.counts, changed: '3'}}]}, traceId).valid, false, 'malformed counts fail closed');
assert.equal(traceIntegrityView({...integrityResponse,policy:undefined},traceId).valid,false,'missing policy cannot imply safe adoption');
assert.equal(traceIntegrityView({...integrityResponse,status:'UNRESOLVED',scope:undefined,reports:[]},traceId).valid,true,'honest unresolved scope is a supported state');
assert.equal(traceIntegrityView({...integrityResponse,status:'NOT_FOUND',reports:[]},traceId).valid,true);
const integrityRequests = integrityRequestState();
const firstRequest = integrityRequests.begin('trace-a');
const secondRequest = integrityRequests.begin('trace-b');
assert.equal(integrityRequests.current(firstRequest, 'trace-a'), false, 'a delayed first Trace response cannot overwrite the new selection');
assert.equal(integrityRequests.current(secondRequest, 'trace-b'), true);
integrityRequests.clear();
assert.equal(integrityRequests.current(secondRequest, 'trace-b'), false, 'reset cancels the visible comparison request');
console.log('presentation behavior passed: explicit priority, raw preservation, unknown, filters, honest paged inventory and semantic rename');

const shipment = { ...route('shipment','business'), module:'region/south', snapshotVersion:'current' };
const supporting = { ...route('recover','internal'), module:'region/north', snapshotVersion:'current' };
const inventory = [supporting, shipment, ...modules];
const pick = (module, options) => initialEndpointSelection(inventory, {bindings:[
  {snapshotVersion:'current', availability:'LINKED',buildIdentity:{module}}]}, options);
assert.equal(pick('region/north').item.id, 'shipment', 'internal-only module cannot outrank a business entry');
assert.equal(pick('region/north').reason, 'EXPLICIT_PRESENTATION_DEFAULT');
assert.equal(pick('region/north',{role:'internal'}).item.id,'recover');
assert.equal(pick('command').item.id,'command');
assert.equal(pick('query').item.id,'query');
assert.equal(pick('region/south').item.id,'shipment');
assert.equal(pick('  ').item.id,'shipment');
assert.equal(initialEndpointSelection([shipment,{...modules[1],snapshotVersion:'baseline'}],queryRuntime).item.id,
  'shipment','a removed API belongs to the baseline even in the current comparison inventory');
