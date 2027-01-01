'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {EventEmitter, once} = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const {setTimeout: delay} = require('node:timers/promises');

// Chrome's DevTools pipe carries NUL-delimited JSON on descriptors 3 and 4.
class DevTools extends EventEmitter {
  constructor(config) {
    super();
    const profile = path.join(config.profile, 'Default');
    fs.mkdirSync(profile, {recursive: true, mode: 0o700});
    fs.writeFileSync(path.join(profile, 'Preferences'), JSON.stringify({
      webkit: {webprefs: {tabs_to_links: true}},
    }));
    this.child = spawn(config.chrome, [
      '--headless', '--no-first-run', '--no-default-browser-check', '--disable-sync',
      '--disable-background-networking', '--disable-component-update', '--disable-breakpad',
      '--disable-crash-reporter', '--disable-quic', '--disable-extensions',
      '--disable-features=MediaRouter,OptimizationHints,AutofillServerCommunication',
      '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
      '--proxy-server=http://127.0.0.1:1', '--proxy-bypass-list=127.0.0.1',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
      `--user-data-dir=${config.profile}`, `--ignore-certificate-errors-spki-list=${config.spki}`,
      '--remote-debugging-pipe', 'about:blank',
    ], {stdio: ['ignore', 'ignore', 'pipe', 'pipe', 'pipe']});
    this.pending = new Map();
    this.nextId = 0;
    this.diagnostics = '';
    const fail = error => {
      this.failure = error;
      for (const {reject} of this.pending.values()) reject(error);
    };
    this.child.on('error', fail);
    this.child.stdio[3].on('error', fail);
    this.child.stdio[4].on('error', fail);
    this.child.stderr.setEncoding('utf8').on('data', data => {
      this.diagnostics = (this.diagnostics + data).slice(-2000);
    });
    this.child.on('exit', (code, signal) => {
      fail(new Error(`Chrome exited (${signal || code})\n${this.diagnostics}`));
    });
    let buffer = '';
    this.child.stdio[4].setEncoding('utf8').on('data', chunk => {
      buffer += chunk;
      let end;
      while ((end = buffer.indexOf('\0')) >= 0) {
        const message = JSON.parse(buffer.slice(0, end));
        buffer = buffer.slice(end + 1);
        if (message.id) {
          const pending = this.pending.get(message.id);
          if (!pending) continue;
          if (message.error) pending.reject(new Error(message.error.message));
          else pending.resolve(message.result);
        } else {
          this.emit(message.method, message.params);
        }
      }
    });
  }

  send(method, params = {}, sessionId = this.sessionId) {
    if (this.failure) return Promise.reject(this.failure);
    const id = ++this.nextId;
    const call = new Promise((resolve, reject) => this.pending.set(id, {resolve, reject}));
    const message = {id, method, params};
    if (sessionId) message.sessionId = sessionId;
    this.child.stdio[3].write(JSON.stringify(message) + '\0');
    const deadline = setTimeout(() => this.pending.get(id)?.reject(new Error(`CDP timed out: ${method}`)), 8000);
    return call.finally(() => {
      clearTimeout(deadline);
      this.pending.delete(id);
    });
  }

  async close() {
    if (this.child.exitCode !== null || this.child.signalCode !== null || !this.child.pid) return;
    const exited = once(this.child, 'exit');
    void this.send('Browser.close', {}, null).catch(() => {});
    if (!await Promise.race([exited.then(() => true), delay(1500, false, {ref: false})])) {
      this.child.kill('SIGKILL');
      await exited;
    }
  }
}

async function until(probe, description) {
  const deadline = Date.now() + 6500;
  while (Date.now() < deadline) {
    const value = await probe();
    if (value) return value;
    await delay(35);
  }
  throw new Error(`Timed out waiting for ${description}`);
}

function methodLabel(method) {
  return `${method.name}${method.descriptor} · ${method.class} · ${method.module}`;
}

function replaceFile(target, source) {
  const temporary = `${target}.replacement`;
  fs.copyFileSync(source, temporary, fs.constants.COPYFILE_EXCL);
  fs.renameSync(temporary, target);
}

async function exercise(cdp, config) {
  const {methods, origin, width} = config;
  const {targetInfos} = await cdp.send('Target.getTargets');
  const {targetId} = targetInfos.find(target => target.type === 'page');
  ({sessionId: cdp.sessionId} = await cdp.send('Target.attachToTarget', {targetId, flatten: true}));
  const errors = [];
  const requests = new Map();
  const methodIndices = new Map();
  cdp.on('Runtime.exceptionThrown', ({exceptionDetails}) => errors.push(exceptionDetails.text));
  cdp.on('Page.javascriptDialogOpening', () => errors.push('Unexpected browser dialog'));
  cdp.on('Network.requestWillBeSent', ({requestId, request}) => {
    const url = new URL(request.url);
    if (url.origin === origin && url.pathname.startsWith('/api/')) requests.set(requestId, {url, request});
  });
  cdp.on('Network.responseReceived', ({requestId, response}) => {
    if (requests.has(requestId)) {
      Object.assign(requests.get(requestId), {status: response.status, headers: response.headers});
    }
  });
  cdp.on('Network.loadingFinished', ({requestId}) => {
    if (requests.has(requestId)) requests.get(requestId).complete = true;
  });
  cdp.on('Fetch.requestPaused', ({requestId, request}) => {
    const allowed = new URL(request.url).origin === origin;
    if (!allowed) errors.push('Unexpected off-origin browser request');
    const command = allowed ? 'Fetch.continueRequest' : 'Fetch.failRequest';
    void cdp.send(command, {requestId, ...(allowed ? {} : {errorReason: 'BlockedByClient'})})
      .catch(error => errors.push(error.message));
  });
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');
  await cdp.send('Network.enable');
  await cdp.send('Fetch.enable', {patterns: [{urlPattern: '*'}]});
  await cdp.send('Network.setExtraHTTPHeaders', {headers: {Authorization: config.authorization}});
  await cdp.send('Emulation.setDeviceMetricsOverride', {width, height: 900, deviceScaleFactor: 1, mobile: false});

  // Evaluate reads UI state. All focus movement, activation and input use Chrome events.
  async function read(fn, ...args) {
    const expression = `(${fn.toString()})(...${JSON.stringify(args)})`;
    const {result, exceptionDetails} = await cdp.send('Runtime.evaluate', {expression, returnByValue: true});
    if (exceptionDetails) throw new Error(result.description || exceptionDetails.text);
    return result.value;
  }

  async function key(name, code, virtualKey, text, modifiers = 0, commands = []) {
    const event = {key: name, code, windowsVirtualKeyCode: virtualKey, modifiers};
    await cdp.send('Input.dispatchKeyEvent', {...event, type: text ? 'keyDown' : 'rawKeyDown', text, commands});
    await cdp.send('Input.dispatchKeyEvent', {...event, type: 'keyUp'});
  }

  const enter = () => key('Enter', 'Enter', 13, '\r');
  const space = () => key(' ', 'Space', 32, ' ');
  const focused = selector => read(css => document.activeElement.matches(css), selector);

  async function tabTo(selector) {
    for (let index = 0; index < 55; index++) {
      if (await focused(selector)) return;
      await key('Tab', 'Tab', 9);
    }
    assert.fail(`Tab could not reach ${selector}`);
  }

  async function apiAfter(pathname, action) {
    const earlier = new Set(requests.keys());
    await action();
    const [requestId, response] = await until(() => {
      const observed = [...requests].filter(([id, item]) => !earlier.has(id) && item.url.pathname === pathname);
      assert.ok(observed.length <= 1, `Expected one ${pathname} request`);
      return observed[0]?.[1].complete && observed[0];
    }, pathname);
    assert.equal(response.request.method, 'GET');
    const headers = Object.fromEntries(Object.entries(response.headers).map(([key, value]) => [key.toLowerCase(), value]));
    assert.equal(headers['cache-control'], 'no-store');
    const {body, base64Encoded} = await cdp.send('Network.getResponseBody', {requestId});
    const json = base64Encoded ? Buffer.from(body, 'base64').toString('utf8') : body;
    assert.ok(!json.includes(path.dirname(config.analysis)), 'An API response contained a local path');
    return {...response, headers, payload: JSON.parse(json)};
  }

  async function choose(side, method) {
    const selector = `#${side}`;
    const expected = methodLabel(method);
    await tabTo(selector);
    const state = () => read(css => {
      const select = document.querySelector(css);
      return {labels: Array.from(select.options, option => option.text), selected: select.selectedOptions[0]?.text};
    }, selector);
    const {labels} = await state();
    assert.ok(labels.includes(expected), `Missing method option ${expected}`);
    const first = method.name[0];
    for (let index = 0; index < labels.length; index++) {
      if ((await state()).selected === expected) return labels;
      // Chrome uses type-ahead to cycle options sharing a first letter.
      await key(first, `Key${first.toUpperCase()}`, first.toUpperCase().charCodeAt(0), first);
    }
    assert.equal((await state()).selected, expected);
    return labels;
  }

  async function search(side, method) {
    const input = `#${side}-filter`;
    await tabTo(input);
    await key('a', 'KeyA', 65, undefined, process.platform === 'darwin' ? 4 : 2, ['SelectAll']);
    await cdp.send('Input.insertText', {text: method.name});
    await tabTo(`${input} + button`);
    const result = await apiAfter('/api/methods', enter);
    assert.equal(result.status, 200);
    assert.equal(result.url.searchParams.get('search'), method.name);
    assert.equal(result.payload.analysisSha256, config.publicationSha);
    const {methods: choices, indices} = result.payload;
    assert.equal(choices.length, indices.length);
    for (const [position, choice] of choices.entries()) {
      const index = indices[position];
      assert.ok(Number.isInteger(index) && index >= 0);
      methodIndices.set(methodLabel(choice), index);
    }
    await until(() => focused(`#${side}`), `${side} methods focus`);
    return choose(side, method);
  }

  async function query(target, start = methods.start) {
    await tabTo('#query');
    const response = await apiAfter('/api/paths', enter);
    const from = methodIndices.get(methodLabel(start));
    const to = methodIndices.get(methodLabel(target));
    assert.ok(Number.isInteger(from) && Number.isInteger(to));
    assert.deepEqual(Object.fromEntries(response.url.searchParams), {
      from: String(from), to: String(to), publication: config.publicationSha,
    });
    await until(() => read(() => !document.querySelector('.pair').inert), 'query completion');
    return response;
  }

  const statusText = () => read(() => document.querySelector('#status').textContent);
  const results = () => read(() => Array.from(document.querySelectorAll('#results > section'), section => ({
    name: section.querySelector('h2').textContent,
    count: section.querySelectorAll(':scope > details').length,
  })));

  async function negative(target) {
    const response = await query(target);
    assert.equal(response.status, 200);
    assert.equal(response.payload.observation, 'NOT_COLLECTED');
    assert.equal(response.payload.status, 'NO_PATH');
    for (const name of ['javaparser', 'wala']) {
      const graph = response.payload.analyzers[name];
      assert.equal(graph.status, 'NO_PATH');
      assert.deepEqual(graph.paths, []);
    }
    assert.deepEqual((await results()).map(section => section.count), [0, 0]);
    assert.match(await read(() => document.querySelector('#results').innerText), /경로 없음/);
    assert.doesNotMatch(await statusText(), /미확인/);
  }

  async function checkPath(section, index, chain, common, kind) {
    const detail = `#results > section:nth-of-type(${section}) > details:nth-of-type(${index})`;
    await tabTo(`${detail} > summary`);
    await space();
    assert.ok(await read(css => document.querySelector(css).open, detail));
    const visible = await read(css => Array.from(document.querySelectorAll(`${css} > ol > li > code`),
      code => ({label: code.textContent, visible: code.getClientRects().length > 0})), detail);
    assert.deepEqual(visible, chain.map(method => ({label: methodLabel(method), visible: true})));
    for (const [edge, shared] of common.entries()) {
      const proof = `${detail} > ol > li:nth-child(${edge + 1}) > details`;
      await tabTo(`${proof} > summary`);
      const label = await read(css => document.activeElement.textContent, `${proof} > summary`);
      assert.equal(label.includes('공통 근거'), shared);
      await enter();
      const evidence = await read(css => {
        const item = document.querySelector(css);
        const content = item.querySelector('span');
        return {open: item.open, visible: content.getClientRects().length > 0, text: content.textContent};
      }, proof);
      assert.ok(evidence.open && evidence.visible, 'Keyboard expansion must reveal edge evidence');
      assert.ok(evidence.text.includes(kind));
      assert.equal(evidence.text.includes('JavaParser + WALA'), shared);
    }
  }

  async function assertDenied(response, expected) {
    assert.equal(response.status, 403);
    assert.equal(response.headers['www-authenticate'], undefined);
    assert.deepEqual(Object.keys(response.payload).sort(), ['error', 'message']);
    assert.equal(response.payload.error, expected);
    await until(() => focused('#status'), 'denial status focus');
    assert.match(await statusText(), /권한/);
    assert.deepEqual(await read(() => ({
      results: document.querySelector('#results').childElementCount,
      choices: Array.from(document.querySelectorAll('#from,#to'), select => select.length),
      filters: Array.from(document.querySelectorAll('input[type=search]'), input => input.value),
      counts: Array.from(document.querySelectorAll('fieldset .row > span'), count => count.textContent),
      queryDisabled: document.querySelector('#query').disabled,
      statusRole: document.querySelector('#status').getAttribute('role'),
    })), {results: 0, choices: [0, 0], filters: ['', ''], counts: ['', ''],
      queryDisabled: true, statusRole: 'status'});
    const screen = await read(() => document.body.innerText);
    for (const method of Object.values(methods)) {
      assert.ok(!screen.includes(method.class) && !response.payload.message.includes(method.class));
    }
    assert.ok(!screen.includes(config.publicationSha), 'The previous publication identity must disappear');
  }

  async function denied(expected) {
    assert.ok((await results()).some(section => section.count), 'Revocation must begin with visible results');
    await assertDenied(await query(methods.end), expected);
    await tabTo('#from-filter + button');
    await assertDenied(await apiAfter('/api/methods', enter), expected);
  }

  const initial = await apiAfter('/api/methods', async () => {
    const navigation = await cdp.send('Page.navigate', {url: `${origin}/`});
    assert.equal(navigation.errorText, undefined);
  });
  assert.equal(initial.status, 200);
  if (config.startupStatus) {
    const {code, label, reason} = config.startupStatus;
    assert.equal(initial.payload.status, code);
    assert.equal(initial.payload.reason, reason);
    await until(() => focused('#status'), `${code} status focus`);
    assert.ok((await statusText()).includes(label));
    assert.ok((await statusText()).includes(reason));
    assert.ok(await read(() => document.querySelector('#query').disabled &&
      document.querySelectorAll('#from option,#to option').length === 0));
    assert.deepEqual(await results(), []);
    assert.deepEqual(errors, []);
    return {width, status: code};
  }
  await until(() => read(() => !document.querySelector('#query').disabled), 'initial method choices');
  assert.match(await read(() => document.querySelector('header').innerText), /실행 관측 미수집/);
  assert.ok((await read(() => document.body.innerText)).includes(config.publicationSha));
  const layout = () => read(() => {
    const viewport = document.documentElement;
    const first = document.querySelector('#start').getBoundingClientRect();
    const second = document.querySelector('#end').getBoundingClientRect();
    return {width: window.innerWidth, overflow: viewport.scrollWidth > viewport.clientWidth,
      stacked: second.top >= first.bottom, sideBySide: second.left >= first.right};
  });
  assert.deepEqual(await layout(), {width, overflow: false, stacked: width === 390, sideBySide: width === 1280});

  if (config.pageCase) {
    const choices = () => read(() => Array.from(document.querySelectorAll('select'), s => s.length));
    assert.deepEqual(await choices(), [60, 60]);
    await tabTo('#from-filter');
    await cdp.send('Input.insertText', {text: '가'.repeat(257)});
    await enter();
    assert.match(await statusText(), /256자/);
    assert.deepEqual(await choices(), [60, 60]);
    await tabTo('#start .row:last-of-type button:last-child');
    const next = await apiAfter('/api/methods', enter);
    assert.equal(next.url.searchParams.get('offset'), '60');
    await until(() => focused('#from'), 'next page');
    assert.deepEqual(await choices(), [1, 60]);
    assert.equal(await read(() => document.querySelector('#from option').text), methodLabel(config.pageCase));
    await tabTo('#start .row:last-of-type button:first-child');
    const previous = await apiAfter('/api/methods', enter);
    assert.equal(previous.url.searchParams.get('offset'), '0');
    await until(() => focused('#from'), 'previous page');
    assert.deepEqual(await choices(), [60, 60]);
    assert.deepEqual(errors, []);
    return {width, page: true};
  }
  await search('from', methods.start);
  const overloads = await search('to', methods.overload);
  assert.ok(overloads.includes(methodLabel(methods.end)));
  await negative(methods.overload);
  await search('to', methods.gate);
  await negative(methods.gate);

  const otherBridge = {...methods.bridge, descriptor: methods.overload.descriptor};
  await search('from', otherBridge);
  await search('to', methods.overload);
  const partial = await query(methods.overload, otherBridge);
  assert.equal(partial.payload.status, 'PARTIAL');
  const wala = partial.payload.analyzers.wala;
  assert.deepEqual(wala.reasons, ['START_OUTSIDE_WALA_REACHABILITY']);
  assert.deepEqual((await results()).map(section => section.count), [1, 0]);
  const partialView = await read(() => document.querySelector('#results > section:nth-of-type(2)').innerText);
  for (const text of ['부분 분석', wala.source.version, ...wala.reasons]) assert.ok(partialView.includes(text));

  await search('from', methods.start);
  await search('to', methods.end);
  const result = await query(methods.end);
  assert.equal(result.status, 200);
  assert.equal(result.payload.observation, 'NOT_COLLECTED');
  assert.equal(result.payload.provenance.analysisSha256, config.publicationSha);
  assert.deepEqual(await results(), [{name: 'JavaParser · 선언 경로', count: 1}, {name: 'WALA · 가능 경로', count: 2}]);
  const shared = [methods.start, methods.bridge, methods.end];
  const polymorphic = [methods.start, methods.worker, methods.end];
  const sharedFirst = methods.bridge.class < methods.worker.class;
  await checkPath(1, 1, shared, [true, true], 'declared-call');
  const possible = sharedFirst ? [[shared, [true, true]], [polymorphic, [false, true]]]
    : [[polymorphic, [false, true]], [shared, [true, true]]];
  assert.deepEqual(result.payload.analyzers.javaparser.paths.map(route => route.methods), [shared]);
  assert.deepEqual(result.payload.analyzers.wala.paths.map(route => route.methods), possible.map(([chain]) => chain));
  for (const [index, [chain, common]] of possible.entries()) {
    await checkPath(2, index + 1, chain, common, 'possible-call');
  }
  assert.equal((await layout()).overflow, false, 'Expanded evidence must fit the viewport');
  assert.ok(await read(() => localStorage.length === 0 && sessionStorage.length === 0 && document.cookie === ''));

  replaceFile(config.analysis, config.otherPublication);
  const mismatch = await query(methods.end);
  assert.equal(mismatch.payload.status, 'MISMATCH');
  assert.match(await statusText(), /불일치/);
  assert.deepEqual(await results(), []);
  replaceFile(config.analysis, config.publication);

  async function restoreResults() {
    await search('from', methods.start);
    await search('to', methods.end);
    const fresh = await query(methods.end);
    assert.equal(fresh.status, 200);
    assert.deepEqual((await results()).map(section => section.count), [1, 2]);
    await checkPath(1, 1, shared, [true, true], 'declared-call');
  }

  await restoreResults();
  const active = `${config.registry}.active`;
  fs.copyFileSync(config.registry, active, fs.constants.COPYFILE_EXCL);
  try {
    replaceFile(config.registry, config.disabled);
    await denied('AUTHENTICATION_REQUIRED');
  } finally {
    fs.renameSync(active, config.registry);
  }
  await restoreResults();
  const revoked = `${config.approval}.revoked`;
  fs.renameSync(config.approval, revoked);
  try {
    await denied('ACCESS_DENIED');
  } finally {
    fs.renameSync(revoked, config.approval);
  }
  assert.deepEqual(errors, []);
  return {width, declaredPaths: 1, possiblePaths: 2, denials: ['AUTHENTICATION_REQUIRED', 'ACCESS_DENIED']};
}

async function main() {
  const config = JSON.parse(fs.readFileSync(0, 'utf8'));
  assert.match(config.origin, /^https:\/\/127\.0\.0\.1:\d+$/);
  const cdp = new DevTools(config);
  try {
    const result = await exercise(cdp, config);
    process.stdout.write(JSON.stringify(result) + '\n');
  } finally {
    await cdp.close();
  }
}

module.exports = {DevTools, until};
if (require.main === module) main().catch(error => {
  process.stderr.write(`${error.stack}\n`);
  process.exitCode = 1;
});
