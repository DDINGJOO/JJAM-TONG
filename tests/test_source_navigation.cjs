'use strict';
const assert = require('node:assert/strict');
const {restore, selectedRow} = require('../jjamtong/tools/evidence_web/static/unified.js');

const summary = {generation:'g1', comparison:{availability:'AVAILABLE'}};
const current = {version:'current', id:'shared'};
const removed = {version:'baseline', id:'shared', changeStatus:'REMOVED'};
const list = {kind:'endpoints', version:'current', q:'orders', offset:20};
const entry = {...list, generation:'g1', selection:{version:'baseline', id:'shared'}};
const visit = restore(entry, summary);
assert.deepEqual(visit.list, list);
assert.equal(selectedRow([current, removed], visit.selection), removed);
assert.equal(selectedRow([current], visit.selection), null);
assert.equal(selectedRow([removed, removed], visit.selection), null);
const methods = restore({...entry, kind:'methods', version:'baseline'}, summary);
assert.equal(methods.list.version, 'baseline');
assert.equal(selectedRow([current, removed], methods.selection), removed);
assert.equal(selectedRow([current, removed], restore({...entry, selection:current}, summary).selection), current);
const empty = {list:{kind:'endpoints', version:'current', q:'', offset:0}, selection:null};
for (const patch of [{generation:'g0'}, {kind:'methods'}, {version:'other'}, {offset:-1},
  {offset:1.5}, {offset:100001}, {q:'a'.repeat(151)}, {selection:{id:1}}, {selection:null, q:null}]) {
  assert.deepEqual(restore({...entry,...patch}, summary), empty);
}
assert.deepEqual(restore(entry, {...summary, comparison:{availability:'UNKNOWN'}}), empty);
assert.deepEqual(restore(null, summary), empty);
