const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const { runInNewContext } = require('node:vm');
const JjamGraphView = require('./static/graph-view.js');

const script = readFileSync(join(__dirname, 'static/service.js'), 'utf8');
const contractHeader = 'X-JJAM-TONG-Query-Contract';
const currentContract = 'jjamtong.service-query.v2';

class Element {
  constructor() {
    this.children = [];
    this.events = new Map();
    this.classList = { toggle() {} };
    this.dataset = {};
    this.value = '';
    this.content = '';
    this.style = {};
    this.clientWidth = 900;
  }

  set textContent(value) {
    this.content = String(value);
    this.children = [];
  }

  get textContent() {
    return this.content + this.children.map(child => child.textContent).join('');
  }

  setAttribute() {}
  scrollTo() {}
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.textContent = ''; this.append(...children); }
  after(sibling) { this.nextElementSibling = sibling; }
  addEventListener(type, callback) { this.events.set(type, callback); }
  emit(type) { this.events.get(type)({ target: this }); }
}

const service = {
  revision: 'a'.repeat(40), sourceSha256: 'b'.repeat(64), capturedAt: '2026-10-15T00:00:00.123456789Z',
  scope: 'SOURCE_DECLARATIONS', runtime: 'not-collected', artifact: 'not-linked',
};
const summary = { schema: 'jjamtong.service-source.v1', service: { ...service, revision: 'c'.repeat(40) } };
const available = {
  schema: summary.schema, service, parseStatus: 'NO_RECORDED_FAILURES', metrics: { failedFiles: 0 },
  limitations: [], provenance: { parser: 'Synthetic parser 2' },
};
const empty = { items: [], total: 0, hiddenCount: 0, offset: 0, limit: 80, hasMore: false };
const emptySearch = {
  ...empty, matchStatus: 'NO_COLLECTED_MATCH', snapshot: available,
  filters: { q: 'rebuild', module: 'jobs', focus: 'all', include_private: true },
};

function startView(respond, respondToRoute, runtimeResponse) {
  const elements = new Map();
  const byId = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const methodsTab = byId('methodsTab');
  methodsTab.dataset = { tab: 'methods' };
  const allMethods = byId('allMethods');
  allMethods.dataset = { focus: 'all' };
  byId('workspace').hidden = true;
  let timer, poll;
  runInNewContext(script, {
    URLSearchParams, AbortController, JjamGraphView, window: { JjamGraphView },
    JjamPresentation: require('./static/service-presentation.js'), setInterval(callback) { poll=callback; }, JjamFederation:{ render(){} },
    document: {
      getElementById: byId,
      createElement: () => new Element(),
      createElementNS: () => new Element(),
      createTextNode: text => ({ textContent: text }),
      querySelectorAll: selector => selector === '.tab' ? [methodsTab] : [allMethods],
    },
    ResizeObserver: class { observe() {} },
    setTimeout(callback) { timer = callback; },
    clearTimeout() { timer = undefined; },
    async fetch(url, options) {
      const { pathname, searchParams } = new URL(url, 'http://localhost');
      assert.equal(options.headers[contractHeader], currentContract);
      const route = pathname.split('/').pop();
      if (['comparison','runtime-context','runtime','runtime-trace','collection-status','trace-integrity','evidence-inputs','pipeline-status'].includes(route)) {
        const response = await runtimeResponse?.(route, searchParams);
        if (response) return {ok: response.status === 200, status: response.status,
          headers:new Headers(response.contract ? {[contractHeader]:response.contract}:{}),json:async()=>response.body};
        return { ok: true, headers:new Headers({ [contractHeader]:currentContract }), json:async () => ({bindings:[]}) };
      }
      const overridden = await respondToRoute?.(route, searchParams);
      const { body, contract } = overridden ?? {
        body: route === 'summary' ? summary : route === 'endpoints' ? empty : await respond(searchParams),
        contract: currentContract,
      };
      return { ok: !body.error, headers: new Headers(contract ? { [contractHeader]: contract } : {}),
        json: async () => body };
    },
  });
  const settle = () => new Promise(setImmediate);
  return {
    byId, settle, poll:()=>poll(),
    async openMethods() { await settle(); methodsTab.emit('click'); await settle(); },
    search(value) { byId('search').value = value; byId('search').emit('input'); },
    runSearch() { timer?.(); },
    get status() { return byId('methodState').textContent; },
    get scope() {
      const scope = byId('methodState').nextElementSibling;
      return !scope || scope.hidden ? '' : scope.textContent;
    },
  };
}

test('an empty search shows the response snapshot and effective filters', async () => {
  const view = startView(() => emptySearch);
  await view.openMethods();

  assert.match(view.status, /수집한 소스 선언 중 일치하는 항목이 없습니다/);
  for (const value of [service.revision, service.sourceSha256, service.capturedAt, service.scope,
    'rebuild', 'jobs', '전체 수집 선언', 'private 포함', '런타임 미수집', '산출물 미연결', 'Synthetic parser 2']) {
    assert.ok(view.scope.includes(value), value);
  }
  assert.ok(!view.scope.includes(summary.service.revision));
  assert.equal(view.byId('methodList').children.length, 0);
});

test('a display filter can hide a collected declaration and the all view can restore it', async () => {
  const view = startView(params => params.get('focus') === 'connected' ? {
    ...emptySearch, filters: { q: '', module: null, focus: 'connected', include_private: true },
    matchStatus: 'FILTERED_OUT', hiddenCount: 1,
  } : {
    ...emptySearch, filters: { q: '', module: null, focus: 'all', include_private: true },
    matchStatus: 'MATCHES', total: 1,
    items: [{ id: 'ledger-tally', name: 'tally', className: 'archive.Ledger', path: 'other/Ledger.java' }],
  });
  await view.openMethods();
  assert.match(view.status, /1개가 표시 필터에 가려졌습니다/);
  assert.match(view.scope, /연결됨/);

  view.byId('allMethods').emit('click');
  await view.settle();
  assert.match(view.status, /총 1개 중 1개/);
  assert.match(view.byId('methodList').textContent, /Ledger\.tally/);
  assert.match(view.scope, /전체 수집 선언/);
});

test('a partial snapshot keeps an empty match bounded and reports the collection limitation', async () => {
  const view = startView(() => ({
    ...emptySearch,
    filters: { q: 'encode', module: null, focus: 'all', include_private: false },
    snapshot: {
      ...available, parseStatus: 'PARTIAL', metrics: { failedFiles: 2 },
      limitations: [{ code: 'PARSE_FAILURE', message: 'Declarations in rejected files are unknown.' }],
    },
  }));
  await view.openMethods();
  assert.match(view.status, /부분 수집/);
  assert.match(view.scope, /파싱 실패 파일2/);
  assert.match(view.scope, /PARSE_FAILURE/);
  assert.match(view.scope, /private 제외/);
});

test('missing metadata and an empty page past the end have distinct outcomes', async () => {
  const legacyView = startView(() => empty);
  await legacyView.openMethods();
  assert.match(legacyView.status, /검색 결과의 상태를 확인할 수 없습니다/);
  assert.match(legacyView.scope, /확인할 수 없음/);

  const pageView = startView(() => ({ ...emptySearch, matchStatus: 'OUT_OF_RANGE', total: 4, offset: 80 }));
  await pageView.openMethods();
  assert.match(pageView.status, /이 페이지에 표시할 선언이 없습니다/);
});

test('paging only combines results from the same snapshot', async () => {
  const view = startView(params => {
    const offset = Number(params.get('offset'));
    const suffix = ['open', 'close', 'recount'][offset];
    return {
      ...emptySearch, matchStatus: 'MATCHES', offset, total: 3, hasMore: offset < 2,
      items: [{ id: suffix, name: suffix, className: 'archive.Ledger' }],
      snapshot: offset < 2 ? available : {
        ...available, service: { ...service, sourceSha256: 'd'.repeat(64) },
      },
    };
  });
  await view.openMethods();
  view.byId('moreMethods').emit('click');
  await view.settle();
  assert.match(view.status, /총 3개 중 2개/);
  assert.equal(view.byId('methodList').children.length, 2);

  view.byId('moreMethods').emit('click');
  await view.settle();
  assert.match(view.status, /검색 결과의 소스 버전이 달라졌습니다/);
  assert.equal(view.byId('methodList').children.length, 0);
  assert.equal(view.scope, '');

  view.byId('retryMethods').emit('click');
  await view.settle();
  assert.match(view.status, /총 3개 중 1개/);
});

test('paging requires a recorded snapshot identity from both responses', async (t) => {
  const legacy = {
    ...available, parseStatus: 'UNKNOWN',
    service: { scope: service.scope, runtime: service.runtime, artifact: service.artifact },
  };
  const missingCapture = {
    ...available, service: { ...legacy.service, sourceSha256: service.sourceSha256 },
  };
  const revisionOnly = {
    ...legacy, service: { ...legacy.service, revision: service.revision },
  };
  const withCaptureTime = capturedAt => ({ ...available, service: { ...service, capturedAt } });
  const impossibleDate = withCaptureTime('2026-02-31T00:00:00Z');
  const missingZone = withCaptureTime('2026-10-15T00:00:00');
  const cases = [
    ['unknown to unknown', legacy, legacy],
    ['known to unknown', available, legacy],
    ['unknown to known', legacy, available],
    ['source digest without a capture time', missingCapture, missingCapture],
    ['revision alone', revisionOnly, revisionOnly],
    ['invalid calendar date', impossibleDate, impossibleDate],
    ['capture time without a timezone', missingZone, missingZone],
  ];
  for (const [name, first, next] of cases) {
    await t.test(name, async () => {
      const offsets = [];
      const view = startView(params => {
        const offset = Number(params.get('offset'));
        offsets.push(offset);
        const row = offset ? 'publishNew' : offsets.length === 1 ? 'collectOld' : 'findAgain';
        return {
          ...emptySearch, matchStatus: 'MATCHES', offset, total: 2, hasMore: offset === 0,
          filters: { q: 'index', module: 'dispatch/cairn', focus: 'all', include_private: true },
          items: [{ id: row, name: row, className: 'cairn.dispatch.ArchiveIndex' }],
          snapshot: offset ? next : offsets.length === 1 ? first : available,
        };
      });
      await view.openMethods();
      assert.match(view.byId('methodList').textContent, /ArchiveIndex\.collectOld/);
      assert.match(view.scope, /dispatch\/cairn/);
      assert.ok(!view.scope.includes(summary.service.revision));

      view.byId('moreMethods').emit('click');
      await view.settle();
      assert.match(view.status, /같은 소스 스냅샷인지 확인할 수 없습니다/);
      assert.equal(view.byId('methodList').children.length, 0);
      assert.equal(view.scope, '');
      assert.equal(view.byId('moreMethods').hidden, true);
      assert.equal(view.byId('retryMethods').hidden, false);

      view.byId('retryMethods').emit('click');
      await view.settle();
      assert.deepEqual(offsets, [0, 1, 0]);
      assert.equal(view.byId('methodList').children.length, 1);
      assert.match(view.byId('methodList').textContent, /ArchiveIndex\.findAgain/);
      assert.ok(view.scope.includes(service.sourceSha256));
    });
  }
});

test('changing the query clears stale evidence, and an older response cannot replace an error', async () => {
  let finishOldRequest;
  const view = startView(params => {
    if (params.get('q') === 'older') return new Promise(resolve => { finishOldRequest = resolve; });
    if (params.get('q') === 'newer') return { error: 'Synthetic query error' };
    return emptySearch;
  });
  await view.openMethods();
  assert.match(view.scope, /rebuild/);

  view.search('older');
  assert.equal(view.scope, '');
  view.runSearch();
  view.search('newer');
  view.runSearch();
  await view.settle();
  finishOldRequest(emptySearch);
  await view.settle();
  assert.equal(view.status, 'Synthetic query error');
  assert.equal(view.scope, '');
  assert.equal(view.byId('retryMethods').hidden, false);
});

test('an old or unrecognized server cannot turn a compatibility failure into an empty page', async (t) => {
  for (const [name, contract, body] of [
    ['legacy invalid query', null, { error: 'INVALID_QUERY', message: 'Invalid filters' }],
    ['unversioned success', null, summary],
    ['unrecognized contract', 'jjamtong.service-query.v9', summary],
  ]) {
    await t.test(name, async () => {
      const routes = [];
      const view = startView(() => emptySearch, route => {
        routes.push(route);
        return { body, contract };
      });
      await view.settle();
      assert.deepEqual(routes, ['summary']);
      assert.equal(view.byId('workspace').hidden, true);
      assert.match(view.byId('pageState').textContent, /계약 버전이 호환되지 않습니다/);
      assert.doesNotMatch(view.byId('pageState').textContent, /Invalid filters|일치하는 항목이 없습니다/);
    });
  }
});

test('an incompatible graph or refresh preserves the last route, source version and evidence', async () => {
  const first = { id: 'intake-sync', name: 'accept', className: 'warehouse.Intake',
    module: 'adapters/receiving', path: 'components/receiving/Intake.java', line: 31 };
  const second = { id: 'invoice-lookup', name: 'find', className: 'billing.Invoice',
    module: 'jobs/accounting', path: 'services/accounting/Invoice.java', line: 14 };
  const endpoints = [
    { id: 'dock', httpMethod: 'PUT', path: '/cargo/receive', handlerId: first.id, module: first.module },
    { id: 'book', httpMethod: 'GET', path: '/ledger/invoices', handlerId: second.id, module: second.module },
  ];
  let summaryContract = currentContract;
  let endpointContract = currentContract;
  let refreshGraphContract = currentContract;
  let summaryRevision = summary.service.revision;
  let graphContract = null;
  let pauseRoute, pause, refreshError, pausePage;
  const view = startView(() => emptySearch, async (route, params) => {
    if (route === pauseRoute) await pause;
    if (route === 'summary') return {
      body: refreshError ?? { ...summary, service: { ...summary.service, revision: summaryRevision } },
      contract: summaryContract,
    };
    if (route === 'endpoints') {
      if (params.get('offset') === '2') {
        await pausePage;
        const third = { id: 'ship', httpMethod: 'GET', path: '/cargo/shipments', module: first.module };
        return { body: { ...empty, offset: 2, items: [third], total: 3 }, contract: currentContract };
      }
      return { body: { ...empty, items: endpoints, total: 3, hasMore: true }, contract: endpointContract };
    }
    if (route === 'method') return { body: { method: params.get('id') === first.id ? first : second }, contract: currentContract };
    const method = params.get('method_id') === first.id ? first : second;
    return {
      body: { rootId: method.id, methods: [method], edges: [] },
      contract: method === first ? refreshGraphContract : graphContract,
    };
  });
  await view.settle();
  const previousGraph = view.byId('graphNodes').textContent;
  const previousIdentifier = view.byId('identifier').textContent;
  assert.match(previousGraph, /Intake\.accept/);
  assert.match(view.byId('graphTitle').textContent, /PUT \/cargo\/receive/);

  view.byId('endpointList').children[1].emit('click');
  await view.settle();
  assert.match(view.byId('pageState').textContent, /계약 버전이 호환되지 않습니다/);
  assert.match(view.byId('pageState').textContent, /마지막으로 확인한 근거/);
  assert.match(view.byId('graphTitle').textContent, /PUT \/cargo\/receive/);
  assert.equal(view.byId('graphNodes').textContent, previousGraph);
  assert.equal(view.byId('identifier').textContent, previousIdentifier);

  graphContract = currentContract;
  view.byId('endpointList').children[1].emit('click');
  await view.settle();
  assert.equal(view.byId('pageState').hidden, true);
  assert.match(view.byId('graphNodes').textContent, /Invoice\.find/);

  summaryContract = 'jjamtong.service-query.v3';
  view.byId('retryAll').emit('click');
  await view.settle();
  assert.equal(view.byId('workspace').hidden, false);
  assert.equal(view.byId('revision').textContent, summary.service.revision);
  assert.match(view.byId('graphNodes').textContent, /Invoice\.find/);

  summaryContract = currentContract;
  summaryRevision = 'd'.repeat(40);
  for (const [listContract, firstGraphContract] of [[null, currentContract], [currentContract, null]]) {
    endpointContract = listContract;
    refreshGraphContract = firstGraphContract;
    const retainedGraph = view.byId('graphNodes').textContent;
    const retainedId = view.byId('identifier').textContent;
    view.byId('retryAll').emit('click');
    await view.settle();
    assert.equal(view.byId('revision').textContent, summary.service.revision);
    assert.equal(view.byId('graphNodes').textContent, retainedGraph);
    assert.equal(view.byId('identifier').textContent, retainedId);
    assert.equal(view.byId('detailBody').hidden, false);
    assert.ok(view.byId('graphTitle').textContent.includes('GET /ledger/invoices'));
    assert.match(view.byId('pageState').textContent, /계약 버전이 호환되지 않습니다/);
  }

  endpointContract = refreshGraphContract = graphContract = currentContract;
  view.byId('retryAll').emit('click');
  await view.settle();
  assert.equal(view.byId('pageState').hidden, true);
  assert.equal(view.byId('revision').textContent, summaryRevision);
  view.byId('endpointList').children[1].emit('click');
  await view.settle();
  assert.match(view.byId('graphTitle').textContent, /GET \/ledger\/invoices/);
  assert.match(view.byId('graphNodes').textContent, /Invoice\.find/);
  summaryRevision = 'e'.repeat(40);
  for (const [route, error] of [['summary', null], ['summary', { error: 'SERVER_UNAVAILABLE' }], ['endpoints', null]]) {
    pauseRoute = route;
    refreshError = error;
    let resume;
    pause = new Promise(resolve => { resume = resolve; });
    view.byId('retryAll').emit('click');
    await view.settle();
    view.byId('endpointList').children[1].emit('click');
    await view.settle();
    resume();
    await view.settle();
    assert.equal(view.byId('revision').textContent, 'd'.repeat(40));
    assert.equal(view.byId('workspace').hidden, false);
    assert.equal(view.byId('pageState').hidden, true);
    assert.equal(view.byId('moreEndpoints').hidden, false);
    assert.match(view.byId('endpointState').textContent, /전체 API 3개 중 현재 2개/);
    assert.ok(view.byId('graphNodes').textContent.includes('Invoice.find'));
  }
  pauseRoute = refreshError = null;
  let resumePage;
  pausePage = new Promise(resolve => { resumePage = resolve; });
  view.byId('moreEndpoints').emit('click');
  await view.settle();
  endpointContract = null;
  view.byId('retryAll').emit('click');
  await view.settle();
  assert.match(view.byId('pageState').textContent, /계약 버전이 호환되지 않습니다/);
  resumePage();
  await view.settle();
  assert.equal(view.byId('revision').textContent, 'd'.repeat(40));
  assert.match(view.byId('endpointState').textContent, /전체 API 3개 중 현재 3개/);
  assert.equal(view.byId('endpointList').children.length, 3);
  assert.ok(view.byId('graphNodes').textContent.includes('Invoice.find'));
});

test('contract errors restore prior search evidence without changing ordinary query error handling', async () => {
  const view = startView(() => emptySearch, (route, params) => {
    if (route !== 'methods') return;
    if (params.get('q') === 'moved') return { body: { error: 'INVALID_QUERY' }, contract: null };
    if (params.get('q') === 'bad') return { body: { error: 'INVALID_QUERY' }, contract: currentContract };
  });
  await view.openMethods();
  assert.match(view.status, /수집한 소스 선언 중 일치하는 항목이 없습니다/);

  view.search('moved');
  view.runSearch();
  await view.settle();
  assert.match(view.status, /계약 버전이 호환되지 않습니다/);
  assert.match(view.scope, /rebuild/);

  view.search('bad');
  view.runSearch();
  await view.settle();
  assert.equal(view.status, 'INVALID_QUERY');
  assert.equal(view.scope, '');
});

test('runtime contract preserves confirmed evidence, access loss removes it, and a new generation waits for its summary',async()=>{
  const target={id:'process',module:'services/money',name:'process',className:'Ledger',path:'service/Ledger.java',line:18};
  const entry={id:'payment',module:target.module,handlerId:target.id,path:'/payments',httpMethod:'POST',
               apiPresentation:{role:'business'}};
  const traceId='f'.repeat(32);
  let next='alpha', delay, skew, denied, runtimeContract=currentContract;
  const view=startView(()=>emptySearch,async route=>{
    if(route==='summary') await delay;
    const body={
      summary:{...summary,workspaceGeneration:next,workspaceStatus:{generation:next}},
      endpoints:{...empty,items:[entry],total:1},
      method:{method:target},
      graph:{rootId:target.id,methods:[target],edges:[]},
    }[route];
    return {body,contract:currentContract};
  },(route,params)=>{
    if(route===denied)return {status:403,body:{error:'ACCESS_DENIED',message:'raw denial'},contract:null};
    if(route===skew)return {status:400,body:{error:'INVALID_QUERY'},contract:runtimeContract};
    const body={
      'runtime-context':{bindings:[{snapshotVersion:'current',availability:'LINKED',buildIdentity:{module:target.module}}]},
      'runtime':{basis:'HTTP_ROUTE_OBSERVED',availability:'LINKED',traces:[{traceId}]},
      'runtime-trace':{availability:'LINKED',trace:{traceId,spans:[{spanId:'abc',className:'Ledger',methodName:'process'}]}},
      'evidence-inputs':{logs:{status:'NOT_CONFIGURED'},sbom:{status:'NOT_CONFIGURED'}},
      'pipeline-status':{generation:next},
    }[route];
    if(body)return {status:200,body,contract:currentContract};
  });
  await view.settle();
  view.byId('runtimeList').children[0].emit('click');
  await view.settle();
  assert.match(view.byId('traceSpans').textContent,/Ledger\.process/);
  for(const contract of ['jjamtong.service-query.v1','unknown',null]){
    runtimeContract=contract;
    for(const route of ['runtime-trace','runtime','runtime-context']){
      skew=route;
      if(route==='runtime-trace')view.byId('runtimeList').children[0].emit('click');
      else view.byId(route==='runtime'?'refreshRuntime':'retryAll').emit('click');
      await view.settle();
      assert.match(view.byId(route==='runtime-context'?'pageState':'runtimeState').textContent,/계약 버전이 호환되지/);
      assert.match(view.byId('traceSpans').textContent,/Ledger\.process/);
      assert.equal(view.byId('traceTitle').textContent,traceId);
    }
  }
  skew=null;
  denied='evidence-inputs';
  view.byId('refreshRuntime').emit('click');await view.settle();
  assert.match(view.byId('additionalEvidenceState').textContent,/권한이 제한/);
  view.byId('runtimeList').children[0].emit('click');await view.settle();
  denied='runtime';
  view.byId('refreshRuntime').emit('click');await view.settle();
  assert.match(view.byId('runtimeState').textContent,/권한이 제한/);
  assert.equal(view.byId('traceSpans').textContent,'');
  assert.equal(view.byId('runtimeList').textContent,'');
  assert.equal(view.byId('traceTitle').textContent,'');
  denied=null;
  view.byId('autoRefresh').checked=true;
  next='bravo';
  let release;
  delay=new Promise(resolve=>{release=resolve;});
  const pending=view.poll();
  await view.settle();
  assert.match(view.byId('pipelineState').textContent,/alpha/);
  release();await pending;
  assert.match(view.byId('pipelineState').textContent,/bravo/);
});
