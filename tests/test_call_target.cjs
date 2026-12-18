'use strict';
const assert = require('node:assert/strict');
const {callTarget} = require('../jjamtong/tools/evidence_web/static/unified.js');

const current = {id:'a', name:'read', className:'x.Store', signature:'read(int)', module:'core'};
const overload = {...current, id:'b', signature:'read(String)', module:'bridge'};
const previous = {...current, signature:'read(long)', module:'legacy'};
assert.equal(callTarget([current, overload], 'b'), overload);
assert.equal(callTarget([overload, current], 'a'), current);
assert.equal(callTarget([previous], 'a'), previous);
assert.equal(callTarget([overload], 'a'), null);
assert.equal(callTarget([previous, current], 'a'), null);
for (const id of [undefined, null, '', ' ', 3]) {
  assert.equal(callTarget([{id}], id), null);
}
