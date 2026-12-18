'use strict';
const assert = require('node:assert/strict');
const {runtimeRenderer} = require('../jjamtong/tools/evidence_web/static/unified.js');

const ref = {run_id:'build-a', index_sha256:'hash-a'};
const id = '123456789012-first';
const other = '123456789012-second';
const doc = {body:{}};
function section() {
  return {
    ownerDocument:doc,
    children:[],
    replaceChildren(...children) {
      if (this.children.includes(doc.activeElement)) doc.activeElement = doc.body;
      this.children = children;
    }
  };
}
function draw(render, ids, build = ref) {
  const buttons = ids.map(id => ({id, button:{
    focus(options) {
      assert.deepEqual(options, {preventScroll:true});
      doc.activeElement = this;
    }
  }}));
  const children = buttons.map(entry => entry.button);
  render(build, children, buttons);
  return children;
}

const render = runtimeRenderer(section());
doc.activeElement = draw(render, [id, other])[0];
const reordered = draw(render, [other, id], {...ref});
assert.equal(doc.activeElement, reordered[1]);
draw(runtimeRenderer(section()), [id]);
assert.equal(doc.activeElement, reordered[1]);
const search = {};
doc.activeElement = search;
draw(render, [id]);
assert.equal(doc.activeElement, search);

for (const [ids, build] of [
  [[], ref], [[other], ref], [[id, id], ref],
  [[id], {...ref, run_id:'build-b'}], [[id], {...ref, index_sha256:'hash-b'}],
  [[id], {}]
]) {
  doc.activeElement = draw(render, [id])[0];
  draw(render, ids, build);
  assert.equal(doc.activeElement, doc.body);
}
