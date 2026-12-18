'use strict';
const assert = require('node:assert/strict');
const { filterTraces } = require('../jjamtong/tools/evidence_web/static/app.js');

const first = Object.freeze({ traceId: 'aaBC12', spanRecords: 2 });
const next = { traceId: '3bc145' };
const page = Object.freeze([first, { traceId: 'other' }, null, {}, { traceId: ' ' }]);
assert.deepEqual(filterTraces(page, ' AABC12 '), [first]);
assert.deepEqual(filterTraces(page, '2 records'), []);
assert.deepEqual(filterTraces(page, '.*'), []);
assert.deepEqual(filterTraces(page, 'bc1'), [first]);
assert.deepEqual(filterTraces([...page, next], 'bc1'), [first, next]);
assert.deepEqual(filterTraces([next], 'bc1'), [next]);
assert.deepEqual(filterTraces(page, ''), [first, page[1]]);
assert.deepEqual(filterTraces([], ''), []);
