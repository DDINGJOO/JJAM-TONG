'use strict';

const {DevTools, until} = require('./call_path_browser.cjs');
const assert = require('node:assert/strict');
const {pathToFileURL} = require('node:url');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');

async function check(chrome, good, missing, symbol, digest) {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'request-chrome-'));
  const cdp = new DevTools({chrome, profile, spki: ''});
  try {
    const {targetInfos} = await cdp.send('Target.getTargets');
    const {targetId} = targetInfos.find(t => t.type === 'page');
    ({sessionId: cdp.sessionId} = await cdp.send('Target.attachToTarget', {targetId, flatten: true}));
    const evaluate = async expression => (await cdp.send('Runtime.evaluate',
      {expression, returnByValue: true})).result.value;
    for (const width of [390, 1280]) {
      await cdp.send('Emulation.setDeviceMetricsOverride',
        {width, height: 800, mobile: false, deviceScaleFactor: 1});
      for (const file of [good, missing]) {
        const url = pathToFileURL(file).href;
        await cdp.send('Page.navigate', {url});
        await until(() => evaluate('location.href === ' + JSON.stringify(url) +
          ' && document.readyState === "complete" && !!document.querySelector("summary")'), 'report');
        async function key(key, windowsVirtualKeyCode) {
          for (const type of ['rawKeyDown', 'keyUp']) {
            await cdp.send('Input.dispatchKeyEvent', {type, key, windowsVirtualKeyCode});
          }
        }
        assert.equal(await evaluate('document.querySelector("details").open'), false);
        await key('Tab', 9);
        assert.equal(await evaluate('document.activeElement.tagName'), 'SUMMARY');
        await key(' ', 32);
        await until(() => evaluate('document.querySelector("details").open'), 'disclosure');
        const text = await evaluate('document.body.innerText');
        assert.equal(await evaluate('innerWidth'), width);
        assert.ok(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'));
        if (file === good) {
          assert.match(text, /MATCHED/);
          assert.match(text, /요청 2 \/ 2/);
          assert.match(text, /JVM 세션/);
          assert.match(text, /child-stdout/);
          assert.match(text, /하위 작업/);
          if (symbol) {
            assert.ok(text.includes(symbol) && text.includes(digest));
            assert.match(text, /하위 작업에서 호출한 Rust 함수/);
          }
        } else {
          if (symbol) assert.ok(!text.includes(symbol) && !text.includes(digest));
          assert.match(text, /UNKNOWN/);
          assert.match(text, /approval-missing/);
          assert.doesNotMatch(text, /MATCHED|JVM 세션|child-stdout/);
        }
        console.log(width, file === good ? 'matched' : 'missing', 'Tab + Space OK');
      }
    }
  } finally {
    await cdp.close();
    fs.rmSync(profile, {recursive: true, force: true});
  }
}
check(...process.argv.slice(2)).catch(e => {console.error(e); process.exitCode = 1;});
