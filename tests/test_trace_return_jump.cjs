'use strict';
const assert = require('node:assert/strict');
const { traceNavigation } = require('../jjamtong/tools/evidence_web/static/app.js');
const build = { repository: 'store', revision: 'rev', module: 'cart', build: 'build', artifactSha256: 'jar' };
const data = { status: 'PARTIAL', analysisRunId: 'run', indexSha256: 'idx', traceId: 't', buildIdentity: build };
const state = { ready: true, ref: { run_id: 'run', index_sha256: 'idx' }, traceId: 't', build };
let focused, click, host;
const back = {
  get isConnected() { return Boolean(host?.isConnected); },
  remove() { host = null; },
  addEventListener(type, fn) { assert.equal(type, 'click'); click = fn; }
};
function row() {
  const item = { isConnected: true, focus() { focused = this; }, scrollIntoView() {},
    firstChild: { after(button) { assert.equal(button, back); host = item; } } };
  return item;
}
const top = row(), mid = row(), leaf = row(), side = row();
const nav = traceNavigation(data, state, back);
nav.move(top, leaf);
assert.equal(host, top);
click();
assert.equal(focused, leaf);
assert.equal(host, null);
focused = null;
click();
assert.equal(focused, null);
data.status = 'OBSERVED';
nav.move(mid, leaf);
nav.move(top, mid);
click();
assert.equal(focused, mid);
nav.move(mid, leaf);
nav.move(side);
click();
assert.equal(focused, side);
for (const patch of [{ traceId: 'other' }, { ref: { ...state.ref, run_id: 'new' } },
  { ref: { ...state.ref, index_sha256: 'new' } }, { build: { ...build, build: 'new' } },
  { build: { ...build, artifactSha256: 'new' } }, { ready: false }]) {
  const original = { ...state };
  nav.move(top, leaf);
  Object.assign(state, patch);
  click();
  assert.equal(focused, top);
  assert.equal(host, null);
  Object.assign(state, original);
}
nav.move(mid, leaf);
leaf.isConnected = false;
click();
assert.equal(focused, mid);
nav.move(top, mid);
top.isConnected = false;
click();
assert.equal(focused, top);
