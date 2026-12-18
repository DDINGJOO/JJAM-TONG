const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const { runInNewContext } = require('node:vm');

const read = name => readFileSync(join(__dirname, 'static', name), 'utf8');
const settle = () => new Promise(setImmediate);

class Element extends EventTarget {
  children = [];
  dataset = {};
  value = '';
  content = '';
  set textContent(text) { this.content = text; this.children = []; }
  get textContent() { return this.content + this.children.map(child => child.textContent).join(''); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  before(...siblings) { this.previous = siblings; }
  setAttribute() {}
  querySelector() { return null; }
}

// Run both scripts so these tests exercise the context request and its delivery to navigation.
function start(context, hash = '#services') {
  const document = new EventTarget(), window = new EventTarget(), location = { hash };
  const nodes = new Map([...read('index.html').matchAll(/ id="([^"]+)"/g)].map(([, id]) => [id, new Element()]));
  const byId = id => nodes.get(id);
  Object.assign(document, { getElementById: byId, createElement: () => new Element(), querySelectorAll: () => [] });
  const sample = {
    ref: { run_id: 'other', index_sha256: 'a'.repeat(64) },
    buildIdentity: { build: 'different', module: 'runner', revision: 'b'.repeat(40) },
    coverage: { wala: {} }
  };
  const methods = [['runner', 'jobs.Export', 'start', '()V'], ['runner', 'web.BoardController', 'create', '()V']];
  const requests = [];
  const scope = {
    document, window, location, URLSearchParams, AbortController, clearTimeout,
    CustomEvent: class extends Event { constructor(name, { detail }) { super(name); this.detail = detail; } },
    ResizeObserver: class { observe() {} },
    async fetch(url) {
      const { pathname, searchParams } = new URL(url, 'http://localhost');
      const route = pathname.split('/').pop();
      if (route === 'snapshots' && context?.denied) {
        return { ok: false, status: context.denied, json: async () => {
          if (context.unreadable) throw new SyntaxError();
          return { message: '계정 상태를 확인해 주세요.' };
        } };
      }
      if (route === 'context' && context?.error) {
        return { ok: false, json: async () => context };
      }
      if (route === 'graph') {
        requests.push(searchParams);
        return { ok: false, json: async () => ({ message: 'graph outside this test' }) };
      }
      const responses = {
        context, snapshots: { snapshots: [sample], offset: 0 }, snapshot: sample,
        methods: { methods, total: methods.length, offset: 0 },
        traces: { traces: [], source: context?.traceSource, offset: 0 },
      };
      if (!responses[route]) throw Error('unavailable');
      return { ok: true, headers: { get: () => context.mode }, json: async () => responses[route] };
    }
  };
  for (const file of ['platform.js', 'app.js']) runInNewContext(read(file), scope);
  return { byId, requests, navigate(page) { location.hash = '#' + page; window.dispatchEvent(new Event('hashchange')); } };
}

test('synthetic evidence is labeled even when context arrives on the overview page', async () => {
  const { byId, navigate, requests } = start({ mode: 'synthetic-preview', traceSource: 'synthetic-sample' }, '#overview');
  assert.doesNotMatch(byId('platformPlaceholder').textContent, /실제 조회|로컬 DB|저장된 캡처/);
  await settle();
  assert.match(byId('platformPlaceholder').textContent, /합성 예제/);
  assert.doesNotMatch(byId('platformPlaceholder').textContent, /실제 조회|로컬 DB|저장된 캡처/);
  navigate('services');
  for (const id of ['pageDataMode', 'modeBadge', 'welcomeMode']) assert.match(byId(id).textContent, /합성 예제/);
  assert.match(byId('platformDescription').textContent, /preview-b.*preview-a.*불일치/);
  byId('snapshotList').children[0].dispatchEvent(new Event('click'));
  await settle();
  assert.match(byId('traceSource').textContent, /합성 예제/);
  assert.match(byId('traceBuild').textContent, /different/);
  assert.equal(requests[0].get('class'), 'jobs.Export', 'the first method wins even if a former demo name appears later');
});

test('failed or unrecognized context never claims a local DB or a synthetic preview', async () => {
  assert.doesNotMatch(read('index.html'), /실제 로컬|로컬 DB|시작 파일 캡처/);
  for (const context of [null, { mode: 'unrecognized' }]) {
    const { byId, navigate } = start(context);
    await settle();
    assert.equal(byId('pageDataMode').textContent, '출처 미확인');
    navigate('overview');
    assert.doesNotMatch(byId('platformPlaceholder').textContent, /실제 조회|로컬 DB|저장된 캡처|합성 예제/);
  }
});

test('local evidence distinguishes captured and unconfigured traces', async () => {
  for (const [traceSource, label] of [['startup-file-capture', '저장된 캡처'], ['not-configured', '미설정']]) {
    const { byId, navigate } = start({ mode: 'local-read-only', traceSource });
    await settle();
    assert.equal(byId('pageDataMode').textContent, '실제 로컬 근거');
    assert.ok(byId('sourceBadge').textContent.includes(label));
    navigate('overview');
    assert.ok(byId('platformPlaceholder').textContent.includes(label));
    assert.doesNotMatch(byId('platformPlaceholder').textContent, /합성 예제|preview-/);
  }
});

test('a tab cannot display responses from a replacement server under its old source', async () => {
  for (const [before, after] of [['local-read-only', 'synthetic-preview'],
                                ['synthetic-preview', 'local-read-only'], ['synthetic-preview', null]]) {
    const context = { mode: before };
    const { byId } = start(context);
    await settle();
    assert.equal(byId('snapshotList').children.length, 1);
    context.mode = after;
    byId('refreshSnapshots').dispatchEvent(new Event('click'));
    await settle();
    assert.equal(byId('snapshotList').children.length, 0);
    assert.match(byId('snapshotState').textContent, /출처.*새로고침/);
  }
});

test('busy context keeps the source unknown and shows the server retry message', async () => {
  const { byId } = start({ error: 'WORKSPACE_BUSY', message: '동시 요청이 많아요. 잠시 후 다시 시도해 주세요.' });
  await settle();
  assert.equal(byId('pageDataMode').textContent, '출처 미확인');
  assert.match(byId('snapshotState').textContent, /동시 요청.*다시/);
  assert.equal(byId('snapshotList').children.length, 0);
});

for (const status of [401, 403]) {
  test('access change clears visible selections, raw evidence and account ' + status, async () => {
    const context = { mode: 'local-read-only', authenticatedUser: 'reader.one' };
    const { byId } = start(context);
    await settle();
    assert.match(byId('sourceBadge').textContent, /로그인 reader\.one/);
    byId('snapshotList').children[0].dispatchEvent(new Event('click'));
    await settle();
    assert.match(byId('snapshotRaw').textContent, /different/);
    context.denied = status;
    byId('refreshSnapshots').dispatchEvent(new Event('click'));
    await settle();
    assert.equal(byId('evidence').hidden, true);
    assert.doesNotMatch(byId('sourceBadge').textContent, /reader\.one/);
    assert.match(byId('connectionBanner').className, /unavailable/);
    assert.match(byId('snapshotState').textContent, /계정 상태/);
    for (const id of ['snapshotList', 'identityFields', 'methodList', 'snapshotRaw', 'traceRaw', 'graphRaw']) {
      assert.equal(byId(id).textContent, '', id);
    }
  });
}

test('unreadable denial body still removes all displayed evidence', async () => {
  const context = { mode: 'local-read-only', authenticatedUser: 'analyst', readSource: 'streaming-replica' };
  const { byId } = start(context);
  await settle();
  assert.match(byId('sourceBadge').textContent, /스트리밍 복제본.*analyst/);
  byId('snapshotList').children[0].dispatchEvent(new Event('click'));
  await settle();
  assert.match(byId('snapshotRaw').textContent, /different/);
  context.denied = 403;
  context.unreadable = true;
  byId('refreshSnapshots').dispatchEvent(new Event('click'));
  await settle();
  assert.equal(byId('snapshotRaw').textContent, '');
  assert.match(byId('snapshotState').textContent, /권한/);
  assert.doesNotMatch(byId('sourceBadge').textContent, /analyst/);
});
