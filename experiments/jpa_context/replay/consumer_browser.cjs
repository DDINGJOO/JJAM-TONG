'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {DevTools, until} = require('../../../tests/call_path_browser.cjs');

async function exercise(cdp, url, width) {
  const origin = new URL(url).origin;
  assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
  const {targetInfos} = await cdp.send('Target.getTargets');
  const {targetId} = targetInfos.find(target => target.type === 'page');
  ({sessionId: cdp.sessionId} = await cdp.send('Target.attachToTarget', {targetId, flatten: true}));
  const errors = [];
  cdp.on('Runtime.exceptionThrown', ({exceptionDetails}) => errors.push(exceptionDetails.text));
  cdp.on('Fetch.requestPaused', ({requestId, request}) => {
    const allowed = new URL(request.url).origin === origin;
    if (!allowed) errors.push('Unexpected off-origin request');
    void cdp.send(allowed ? 'Fetch.continueRequest' : 'Fetch.failRequest',
      {requestId, ...(allowed ? {} : {errorReason: 'BlockedByClient'})}).catch(error => errors.push(error.message));
  });
  await cdp.send('Page.enable');
  await cdp.send('Network.enable');
  await cdp.send('Runtime.enable');
  await cdp.send('Fetch.enable', {patterns: [{urlPattern: '*'}]});
  await cdp.send('Emulation.setDeviceMetricsOverride', {width, height: 900, deviceScaleFactor: 1, mobile: false});
  const navigation = await cdp.send('Page.navigate', {url});
  assert.ok(!navigation.errorText, navigation.errorText);

  // Evaluations only read the DOM. Focus, selection and activation use browser key events.
  async function read(fn, ...args) {
    const expression = `(${fn.toString()})(...${JSON.stringify(args)})`;
    const {result, exceptionDetails} = await cdp.send('Runtime.evaluate', {expression, returnByValue: true});
    if (exceptionDetails) throw new Error(result.description || exceptionDetails.text);
    return result.value;
  }
  async function key(name, code, windowsVirtualKeyCode, text) {
    const event = {key: name, code, windowsVirtualKeyCode};
    await cdp.send('Input.dispatchKeyEvent', {type: text ? 'keyDown' : 'rawKeyDown', ...event, text});
    await cdp.send('Input.dispatchKeyEvent', {type: 'keyUp', ...event});
  }
  async function focus(selector, label) {
    for (let tries = 0; tries < 90; tries++) {
      if (await read((css, text) => document.activeElement.matches(css) &&
          (!text || document.activeElement.innerText.includes(text)), selector, label)) return;
      await key('Tab', 'Tab', 9);
    }
    assert.fail(`Tab could not reach ${selector} ${label || ''}`);
  }
  const enter = () => key('Enter', 'Enter', 13, '\r');
  const space = () => key(' ', 'Space', 32, ' ');
  const content = css => read(selector => document.querySelector(selector)?.innerText, css);
  const labels = css => read(selector => [...document.querySelectorAll(selector)].map(node => node.innerText), css);
  const methodNames = () => labels('#methodList .method b');
  const callsites = () => labels('#callsiteList button');
  const graphNodes = () => labels('#graphNodes button b');
  const waitText = (css, text) => until(async () => (await content(css))?.includes(text), `${css} ${text}`);
  const graph = async (method, version) => {
    await focus('#methodList .method', method);
    await enter();
    await waitText('#detailTitle', method);
    await waitText('#graphState', `직접 정적 후보 · ${version}`);
  };

  await until(() => read(() => document.querySelector('#workspace')?.hidden === false), 'source workspace');
  await focus('#analysisOverview > summary');
  await enter();
  await focus('#applicationPanel > summary');
  await enter();
  await waitText('#applicationList', 'archive.ArchiveApplication');
  await waitText('#applicationList', 'src/main/java/archive/ArchiveApplication.java');
  await waitText('#applicationPanel > .helper', '실제 기동');
  await focus('#endpointsTab');
  await key('End', 'End', 35);
  await waitText('#methodList', 'Lookup.bySection');
  assert.ok(!(await methodNames()).includes('Shelf.getSection'));
  assert.ok(!(await methodNames()).includes('Shelf.getId'));

  await graph('Lookup.bySection', 'current');
  assert.ok((await graphNodes()).includes('ShelfStore.findBySection'));
  await focus('#methodList .method', 'ShelfStore.findBySection');
  assert.match(await read(() => document.activeElement.innerText), /abstract/);
  await focus('#includePrivate');
  await space();
  await focus('[data-focus="all"]');
  await enter();
  await waitText('#methodList', 'Shelf.getSection');
  assert.ok(!(await methodNames()).includes('Lookup.matches'));
  await graph('Lookup.sameId', 'current');
  await focus('#callsiteTitle');
  await enter();
  const generatedSites = (await callsites()).filter(text => /getId.*대상 미해결/s.test(text));
  assert.equal(generatedSites.length, 2, JSON.stringify(await callsites()));
  assert.ok(!(await graphNodes()).includes('Shelf.getId'));
  await focus('#callsiteList .boundary', 'left.getId');
  await enter();
  await waitText('#callsiteDetail', 'src/main/java/archive/Lookup.java');
  await focus('#includePrivate');
  await space();
  await waitText('#methodList', 'Lookup.matches');
  await graph('Shelf.getSection', 'current');
  await waitText('#detailSummary', 'src/main/java/archive/Shelf.java');

  await graph('Lookup.byId', 'current');
  await focus('#callsiteList .boundary', '외부 선언 경계');
  await enter();
  await waitText('#callsiteDetail', 'org.springframework.data.repository.CrudRepository');
  assert.ok(!(await graphNodes()).some(name => name.includes('findById')));

  await focus('[data-focus="connected"]');
  await enter();
  await focus('#snapshotFilter');
  await key('기', 'KeyR', 82, '기');
  assert.equal(await read(() => document.querySelector('#snapshotFilter').value), 'baseline');
  await key('Tab', 'Tab', 9);
  await waitText('#applicationList', 'components/catalogue/java/archive/ArchiveApplication.java');
  await waitText('#methodList', 'Lookup.sameId');
  assert.ok(!(await methodNames()).includes('Shelf.getSection'));
  await graph('Lookup.sameId', 'baseline');
  await waitText('#graphNodes', 'Shelf.getId');
  assert.ok((await graphNodes()).includes('RecordKey.getId'));
  await focus('#search');
  const getterSearch = 'getId';
  for (const letter of getterSearch) {
    const upper = letter.toUpperCase();
    await key(letter, `Key${upper}`, upper.charCodeAt(0), letter);
  }
  await waitText('#methodState', '일치하는 선언 2개가 표시 필터에 가려졌습니다.');
  assert.deepEqual(await methodNames(), []);
  assert.equal(await read(() => document.querySelector('[data-focus="connected"]').getAttribute('aria-pressed')), 'true');
  await focus('[data-focus="all"]');
  await enter();
  await waitText('#methodList', 'Shelf.getId');
  assert.deepEqual((await methodNames()).sort(), ['RecordKey.getId', 'Shelf.getId']);
  await focus('#search');
  for (let i = 0; i < getterSearch.length; i++) await key('Backspace', 'Backspace', 8);
  await waitText('#methodList', 'Lookup.sameId');
  await waitText('#methodList', 'Shelf.getSection');
  await graph('Lookup.sameId', 'baseline');
  assert.ok((await graphNodes()).includes('Shelf.getId'));
  assert.ok((await graphNodes()).includes('RecordKey.getId'));
  assert.equal((await callsites()).filter(text => /getId.*대상 미해결/s.test(text)).length, 0);
  assert.ok((await graphNodes()).includes('Lookup.matches'));
  await focus('#includePrivate');
  await space();
  await waitText('#graphState', 'private 선언 1개 숨김');
  assert.ok(!(await graphNodes()).includes('Lookup.matches'));
  await focus('#includePrivate');
  await space();
  await waitText('#graphNodes', 'Lookup.matches');
  await focus('#graphNodes button', 'Shelf.getId');
  await enter();
  await waitText('#detailTitle', 'Shelf.getId');
  await waitText('#detailSummary', 'components/catalogue/java/archive/Shelf.java');
  const viewport = await read(() => ({width: innerWidth, scroll: document.documentElement.scrollWidth}));
  assert.equal(viewport.width, width);
  assert.ok(viewport.scroll <= width, `Page overflows ${width}px viewport: ${viewport.scroll}px`);
  assert.deepEqual(errors, []);
  return {width, generatedUnresolvedSites: generatedSites.length, manualGetter: 'baseline', connectedGetterSearchHidden: 2,
    connectedCallGraph: true, applicationDeclaration: true, repositoryExternalBoundary: true, privateAndGetterFilters: true};
}

async function main() {
  const config = JSON.parse(fs.readFileSync(0, 'utf8'));
  const evidence = [];
  for (const width of [390, 1280]) {
    const cdp = new DevTools({...config, spki: '', profile: path.join(config.profile, String(width))});
    try {
      evidence.push(await exercise(cdp, config.url, width));
    } finally {
      await cdp.close();
    }
  }
  console.log(JSON.stringify(evidence));
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
