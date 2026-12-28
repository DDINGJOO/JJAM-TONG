'use strict';

const assert = require('node:assert/strict');
const {spawn, execFileSync} = require('node:child_process');
const {createHash} = require('node:crypto');
const {EventEmitter, once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {setTimeout: delay} = require('node:timers/promises');

// Run from the worktree with node tests/test_trace_call_graph_consumers.cjs.
const repo = path.resolve(__dirname, '..');
const inputs = ['approval', 'graph', 'trace'];
const deadline = Date.now() + 180_000;

function chromeBinary() {
  const installed = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
  const names = process.env.JJAMTONG_TEST_CHROME ? [process.env.JJAMTONG_TEST_CHROME]
    : [installed, 'google-chrome', 'chromium', 'chromium-browser'];
  for (const name of names) {
    const candidates = name.includes(path.sep) ? [path.resolve(name)]
      : (process.env.PATH || '').split(path.delimiter).map(dir => path.join(dir, name));
    for (const candidate of candidates) {
      if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) return candidate;
    }
  }
  throw new Error('Set JJAMTONG_TEST_CHROME to an installed Chrome or Chromium executable');
}

function watch(child) {
  let failure;
  let stderr = '';
  child.on('error', error => { failure = error; });
  child.stderr.setEncoding('utf8').on('data', chunk => { stderr = (stderr + chunk).slice(-3000); });
  return () => {
    if (failure) throw failure;
    if (child.exitCode !== null || child.signalCode !== null) {
      throw new Error(`${child.spawnfile} exited (${child.signalCode || child.exitCode})\n${stderr}`);
    }
  };
}

async function stop(child, signal = 'SIGTERM') {
  if (!child.pid || child.exitCode !== null || child.signalCode !== null) return;
  const exited = once(child, 'exit');
  child.kill(signal);
  if (!await Promise.race([exited.then(() => true), delay(1500, false, {ref: false})])) {
    child.kill('SIGKILL');
    await exited;
  }
}

async function until(probe, label, ms = 6500) {
  const end = Math.min(Date.now() + ms, deadline);
  while (Date.now() < end) {
    const result = await probe();
    if (result) return result;
    await delay(30);
  }
  throw new Error(`Timed out waiting for ${label}`);
}

// Chrome's DevTools pipe carries NUL-delimited JSON on descriptors 3 and 4.
class DevTools extends EventEmitter {
  constructor(chrome, profile) {
    super();
    const preferences = path.join(profile, 'Default');
    fs.mkdirSync(preferences, {recursive: true, mode: 0o700});
    fs.writeFileSync(path.join(preferences, 'Preferences'), '{"webkit":{"webprefs":{"tabs_to_links":true}}}');
    this.child = spawn(chrome, [
      '--headless', '--no-first-run', '--no-default-browser-check', '--disable-sync',
      '--disable-background-networking', '--disable-component-update', '--disable-breakpad',
      '--disable-crash-reporter', '--disable-quic', '--disable-extensions',
      '--disable-features=MediaRouter,OptimizationHints,AutofillServerCommunication',
      '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
      '--proxy-server=http://127.0.0.1:1', '--proxy-bypass-list=127.0.0.1',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
      `--user-data-dir=${profile}`, '--remote-debugging-pipe', 'about:blank',
    ], {stdio: ['ignore', 'ignore', 'pipe', 'pipe', 'pipe']});
    this.check = watch(this.child);
    this.pending = new Map();
    this.nextId = 0;
    const fail = error => {
      this.failure = error;
      for (const {reject} of this.pending.values()) reject(error);
    };
    this.child.on('error', fail);
    this.child.on('exit', () => {
      try { this.check(); } catch (error) { fail(error); }
    });
    this.child.stdio[3].on('error', fail);
    this.child.stdio[4].on('error', fail);
    let buffer = '';
    this.child.stdio[4].setEncoding('utf8').on('data', chunk => {
      buffer += chunk;
      let end;
      while ((end = buffer.indexOf('\0')) >= 0) {
        const {id, result, error, method, params} = JSON.parse(buffer.slice(0, end));
        buffer = buffer.slice(end + 1);
        if (!id) this.emit(method, params);
        else if (error) this.pending.get(id)?.reject(new Error(error.message));
        else this.pending.get(id)?.resolve(result);
      }
    });
  }

  async send(method, params = {}) {
    if (this.failure) throw this.failure;
    assert.ok(Date.now() < deadline, 'Browser test exceeded its 3-minute deadline');
    const id = ++this.nextId;
    const reply = new Promise((resolve, reject) => this.pending.set(id, {resolve, reject}));
    const timer = setTimeout(() => this.pending.get(id)?.reject(new Error(`CDP timed out: ${method}`)),
      Math.min(8000, deadline - Date.now()));
    try {
      this.child.stdio[3].write(JSON.stringify({id, method, params, sessionId: this.sessionId}) + '\0');
      return await reply;
    } finally {
      clearTimeout(timer);
      this.pending.delete(id);
    }
  }

  async read(fn, ...args) {
    const expression = `(${fn.toString()})(...${JSON.stringify(args)})`;
    const {result, exceptionDetails} = await this.send('Runtime.evaluate', {expression, returnByValue: true});
    if (exceptionDetails) throw new Error(result.description || exceptionDetails.text);
    return result.value;
  }
}

function makeFiles(folder) {
  const record = require(path.join(repo, 'docs/experiments/boot-method-evidence-results.json'));
  const graph = record.graphs.wala;
  const trace = record.trace;
  const graphBytes = JSON.stringify(graph);
  const traceBytes = JSON.stringify(trace);
  const sha = bytes => createHash('sha256').update(bytes, 'utf8').digest('hex');
  const file = (label, bytes) => {
    const filename = path.join(folder, `367-private-${label}.json`);
    fs.writeFileSync(filename, bytes, {encoding: 'utf8', mode: 0o600});
    return filename;
  };
  const tenant = graph.request.ref.tenant;
  const approval = {
    read: true, tenant, traceTenant: tenant, analysisRunId: record.analysisRunId,
    indexSha256: record.indexSha256, analysisConfigSha256: trace.analysisConfigSha256,
    telemetryConfigSha256: record.telemetryConfigSha256, buildIdentity: record.buildIdentity,
    analyzer: 'wala', traceId: trace.traceId, graphSha256: sha(graphBytes), traceSha256: sha(traceBytes),
  };
  const graphFile = file('graph', graphBytes);
  const traceFile = file('trace', traceBytes);
  const oversized = file('oversized-graph', graphBytes);
  fs.truncateSync(oversized, 10 * 1024 * 1024 + 1);
  const approved = (label, fields = {}) => file(`${label}-approval`, JSON.stringify({...approval, ...fields}));
  const good = [approved('matching'), graphFile, traceFile];
  const timedGraph = JSON.stringify({...graph, reasons:['TIME_BUDGET', '/private/graph']});
  const rootTrace = JSON.stringify({...trace, spans:[{...trace.spans[0],parentSpanId:null}], edges:[],
    collectionReasons:['TELEMETRY_CONFIG_MISMATCH','/private/trace'],
    rejected:[{spanId:trace.spans[1].spanId, reason:'TELEMETRY_CONFIG_MISMATCH'}]});
  const limited = [approved('partial', {graphSha256:sha(timedGraph), traceSha256:sha(rootTrace)}),
    file('timed', timedGraph), file('root', rootTrace)];
  const alternateTrace = (label, value) => {
    const bytes = JSON.stringify(value);
    return [approved(label, {traceSha256: sha(bytes)}), graphFile, file(label, bytes)];
  };
  const {edges, ...withoutParentEvidence} = trace;
  assert.ok(edges.length > 0);
  assert.notDeepEqual(record.otherSnapshot.buildIdentity, approval.buildIdentity);
  const anotherTraceId = trace.traceId.replace(/^./, digit => digit === 'a' ? 'b' : 'a');
  const early = JSON.stringify({...graph, status:'UNRESOLVED', methods:[], calls:[],
    coverage:{}, reasons:['TIME_BUDGET']});
  const failures = [
    ['early timeout', 'UNKNOWN', [approved('timeout', {graphSha256:sha(early)}),
      file('early',early), traceFile], /정적 그래프 조회가 시간 상한/],
    ['all rejected', 'UNKNOWN', alternateTrace('rejected', {...trace,status:'UNRESOLVED',
      spans:[],edges:[],rejected:trace.spans.map(s=>({spanId:s.spanId,reason:'TELEMETRY_CONFIG_MISMATCH'})),
      collectionReasons:['TELEMETRY_CONFIG_MISMATCH','NO_MATCHING_SPANS']}), /요청 기록에서 계측 설정/],
    ['other build', 'MISMATCH', [approved('build', {buildIdentity: record.otherSnapshot.buildIdentity}), graphFile, traceFile]],
    ['different Trace ID', 'MISMATCH', [approved('trace-id', {traceId: anotherTraceId}), graphFile, traceFile]],
    ['different Trace tenant', 'DENIED', [approved('tenant', {traceTenant: `${tenant}-outside`}), graphFile, traceFile]],
    ['read denied', 'DENIED', [approved('denied', {read: false}), graphFile, traceFile]],
    ['approval incomplete', 'UNKNOWN', [approved('incomplete', {traceSha256: undefined}), graphFile, traceFile]],
    ['no parent evidence', 'UNKNOWN', alternateTrace('no-edges', withoutParentEvidence)],
    ['Flow summary', 'UNSUPPORTED', alternateTrace('flow', {schema: 'jjamtong.flow.v1', stage: 'analysis', summary: {count: 9}})],
    ['changed graph bytes', 'MISMATCH', [good[0], file('changed-graph', graphBytes + '\n'), traceFile]],
    ['oversized graph', 'PARTIAL', [good[0], oversized, traceFile], /상한/],
    ['file removed after selection', 'ERROR', [good[0], graphFile, file('unreadable', traceBytes)]],
  ];
  return {good, limited, failures, edges, identities: [trace.traceId, anotherTraceId, record.analysisRunId, record.indexSha256,
    record.buildIdentity.build, record.otherSnapshot.buildIdentity.build, ...trace.spans.map(span => span.spanId)]};
}

async function exercise(cdp, origin, width, files) {
  const {targetInfos} = await cdp.send('Target.getTargets');
  const {targetId} = targetInfos.find(target => target.type === 'page');
  ({sessionId: cdp.sessionId} = await cdp.send('Target.attachToTarget', {targetId, flatten: true}));
  const errors = [];
  let comparing = false;
  cdp.on('Runtime.exceptionThrown', ({exceptionDetails}) => errors.push(exceptionDetails.text));
  cdp.on('Fetch.requestPaused', ({requestId, request}) => {
    const allowed = !comparing && new URL(request.url).origin === origin;
    if (!allowed) errors.push(`Unexpected ${comparing ? 'comparison' : 'off-origin'} request (${request.method})`);
    void cdp.send(allowed ? 'Fetch.continueRequest' : 'Fetch.failRequest',
      {requestId, ...(allowed ? {} : {errorReason: 'BlockedByClient'})}).catch(error => errors.push(error.message));
  });
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');
  await cdp.send('Fetch.enable', {patterns: [{urlPattern: 'http://*'}, {urlPattern: 'https://*'}]});
  await cdp.send('Page.setInterceptFileChooserDialog', {enabled: true});
  await cdp.send('Emulation.setDeviceMetricsOverride', {width, height: 900, deviceScaleFactor: 1, mobile: false});

  async function key(name, code, windowsVirtualKeyCode, text) {
    const event = {key: name, code, windowsVirtualKeyCode};
    await cdp.send('Input.dispatchKeyEvent', {...event, type: text ? 'keyDown' : 'rawKeyDown', text});
    await cdp.send('Input.dispatchKeyEvent', {...event, type: 'keyUp'});
  }
  const tab = () => key('Tab', 'Tab', 9);
  const enter = () => key('Enter', 'Enter', 13, '\r');
  const focused = css => cdp.read(selector => document.activeElement.matches(selector), css);
  async function tabTo(css) {
    for (let i = 0; i < 70; i++) {
      if (await focused(css)) return;
      await tab();
    }
    assert.fail(`Tab could not reach ${css}`);
  }
  async function eventAfter(name, action) {
    const [[event]] = await Promise.all([
      once(cdp, name, {signal: AbortSignal.timeout(6500)}), action(),
    ]).catch(error => { throw new Error(`${name}: ${error.message}`); });
    return event;
  }

  const link = 'a[href="/trace-call-graph"]';
  // Navigation cancels pending service requests and invalidates their Fetch IDs.
  const idle = new Set();
  cdp.on('Page.lifecycleEvent', ({name, loaderId}) => {
    if (name === 'networkIdle') idle.add(loaderId);
  });
  await cdp.send('Page.setLifecycleEventsEnabled', {enabled: true});
  const {loaderId} = await cdp.send('Page.navigate', {url: `${origin}/service-analysis`});
  await until(() => idle.has(loaderId), 'initial service requests to finish', 10_000);
  assert.equal(await cdp.read(() => location.pathname), '/service-analysis');
  assert.ok(await cdp.read(css => Boolean(document.querySelector(css)), link), `Missing service link ${link}`);
  await tabTo(link);
  await eventAfter('Page.loadEventFired', enter);
  assert.equal(await cdp.read(() => location.pathname), '/trace-call-graph');
  assert.ok(await cdp.read(() => Boolean(document.querySelector('input[type="file"]#approval'))),
    'The service CLI did not serve the trace comparison page');
  comparing = true;

  async function checkLayout() {
    assert.deepEqual(await cdp.read(() => ({width: innerWidth,
      overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth})),
    {width, overflow: false});
  }

  async function checkEmptyResults() {
    const result = await cdp.read(identities => {
      const results = document.querySelector('#results');
      return {children: results.childElementCount, hasText: Boolean(results.textContent.trim()),
        hasIdentity: identities.some(id => document.body.textContent.includes(id)),
        hasCount: Boolean(document.querySelector('#staticCount,#observedCount,#bothCount'))};
    }, files.identities);
    assert.deepEqual(result, {children: 0, hasText: false, hasIdentity: false, hasCount: false});
  }

  async function compare(paths, expected, removeTrace = false) {
    await tabTo('#approval');
    for (const [index, id] of inputs.entries()) {
      if (index) await tab();
      assert.ok(await focused(`input[type="file"]#${id}`), `Expected keyboard focus on #${id}`);
      const chooser = await eventAfter('Page.fileChooserOpened', enter);
      assert.equal(chooser.mode, 'selectSingle');
      assert.ok(chooser.backendNodeId, `Missing chooser node for #${id}`);
      await cdp.send('DOM.setFileInputFiles', {backendNodeId: chooser.backendNodeId, files: [paths[index]]});
      assert.equal(await cdp.read(() => document.activeElement.files?.length), 1, `No file selected in #${id}`);
      await checkEmptyResults();
      assert.ok(await cdp.read(() => !document.body.innerText.includes('367-private-')), 'File name exposed');
    }
    // Intercepting the chooser leaves a real File backed by this path. Remove it before comparison reads it.
    if (removeTrace) fs.unlinkSync(paths[2]);
    await tab();
    assert.ok(await focused('button#compare'), 'Expected keyboard focus on Compare');
    await enter();
    const status = await until(() => cdp.read(() => {
      const status = document.querySelector('#status');
      const cleared = [...document.querySelectorAll('input[type=file]')].every(input => input.files.length === 0);
      return status === document.activeElement && status.dataset.state && cleared &&
        {state: status.dataset.state, text: status.innerText.trim(), tabIndex: status.tabIndex};
    }), 'focused result status and cleared file inputs');
    assert.equal(status.state, expected);
    assert.ok(status.text, 'Missing visible status');
    assert.equal(status.tabIndex, -1);
    await checkLayout();
    return status.text;
  }

  async function matchingRun() {
    assert.match(await compare(files.good, 'PARTIAL'), /정적 분석에서 일부 호출 대상을 확인하지 못했습니다/);
    const result = await cdp.read(() => ({
      counts: ['staticCount', 'observedCount', 'bothCount'].map(id => document.getElementById(id).innerText.trim()),
      legend: document.querySelector('#legend').innerText,
      text: document.querySelector('#results').innerText,
      observed: [...document.querySelectorAll('#results details[data-kind="observed"] > summary')]
        .map(summary => summary.innerText),
    }));
    assert.deepEqual(result.counts, ['15', '9', '3']);
    assert.match(result.legend, /정적/);
    assert.match(result.legend, /관측/);
    assert.match(result.text, /WALA[^\n]*PARTIAL/i);
    assert.match(result.text, /Trace[^\n]*PARTIAL/i);
    assert.equal(result.observed.length, 9);
    assert.ok(result.observed.some(label => label.includes('미확인')), 'Unresolved method must remain an observed relation');
    const summary = '#results details[data-kind="both"] > summary';
    await tabTo(summary);
    const expanded = () => cdp.read(() => {
      const summary = document.activeElement;
      const details = summary.parentElement;
      return {open: details.open, body: details.innerText.replace(summary.innerText, '').trim()};
    });
    assert.deepEqual(await expanded(), {open: false, body: ''});
    await key(' ', 'Space', 32, ' ');
    const evidence = await expanded();
    assert.equal(evidence.open, true);
    assert.match(evidence.body, /정적|WALA/i);
    assert.match(evidence.body, /관측|부모|자식/);
    assert.ok(files.edges.some(({parentSpanId, childSpanId}) =>
      evidence.body.includes(parentSpanId) && evidence.body.includes(childSpanId)), 'Missing original parent–child evidence');
    assert.doesNotMatch(evidence.body, /367-private-/);
    await checkLayout();
  }

  await checkLayout();
  const limitedStatus = await compare(files.limited, 'PARTIAL');
  assert.match(limitedStatus, /정적 그래프 조회가 시간 상한/);
  assert.match(limitedStatus, /요청 기록에서 계측 설정/);
  assert.doesNotMatch(limitedStatus, /private/);
  assert.deepEqual(await cdp.read(() => ['staticCount', 'observedCount', 'bothCount']
    .map(id => document.getElementById(id).innerText.trim())), ['15', '0', '0']);
  await matchingRun();
  for (const [label, state, paths, reason] of files.failures) {
    try {
      const status = await compare(paths, state, label === 'file removed after selection');
      if (reason) assert.match(status, reason);
      await checkEmptyResults();
      await matchingRun();
    } catch (error) {
      throw new Error(`${width}px ${label}: ${error.message}`, {cause: error});
    }
  }
  assert.ok(await cdp.read(() => localStorage.length === 0 && sessionStorage.length === 0 && document.cookie === ''));
  assert.deepEqual(errors, []);
  console.log(`${width}px: 15 static, 9 observed, 3 both; ${files.failures.length} failure/recovery cases passed`);
}

async function main() {
  const chrome = chromeBinary();
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'trace-call-graph-'));
  const python = process.env.PYTHON || 'python3';
  let service;
  try {
    const snapshot = path.join(folder, 'snapshot.json');
    fs.writeFileSync(snapshot, execFileSync(python, ['-B', '-c',
      'import json; from jjamtong.tools.service_analysis.test_workspace import fixture; print(json.dumps(fixture()))'],
    {cwd: repo, timeout: 10_000}));
    service = spawn(python, ['-B', '-u', '-m', 'jjamtong.tools.service_analysis', '--snapshot', snapshot, '--port', '0'],
      {cwd: repo, stdio: ['ignore', 'pipe', 'pipe']});
    const check = watch(service);
    let output = '';
    service.stdout.setEncoding('utf8').on('data', chunk => { output += chunk; });
    const [, origin] = await until(() => {
      check();
      return output.match(/^Source analysis: (http:\/\/127\.0\.0\.1:\d+)\/service-analysis$/m);
    }, 'service CLI loopback URL', 10_000);
    for (const width of [390, 1280]) {
      const run = fs.mkdtempSync(path.join(folder, `${width}-`));
      const files = makeFiles(run);
      const cdp = new DevTools(chrome, path.join(run, 'profile'));
      try {
        await exercise(cdp, origin, width, files);
      } finally {
        await stop(cdp.child);
      }
    }
  } finally {
    if (service) await stop(service);
    fs.rmSync(folder, {recursive: true, force: true});
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
