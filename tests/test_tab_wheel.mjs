import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const code = fs.readFileSync(new URL('../web/js/app.js', import.meta.url), 'utf8');
const start = code.indexOf('  function bindTabWheelScroll(');
assert.ok(start >= 0);
const context = vm.createContext({});
vm.runInContext(code.slice(start, code.indexOf('  /*', start)), context);
let handler;
const target = {
  addEventListener(type, callback, options) {
    assert.equal(type, 'wheel');
    assert.equal(options.passive, false);
    handler = callback;
  },
};
const scroller = { scrollWidth: 1000, clientWidth: 200, scrollLeft: 0 };
context.bindTabWheelScroll(target, scroller);
function wheel(values = {}) {
  let prevented = false;
  handler({ deltaX: 0, deltaY: 100, deltaMode: 0, ctrlKey: false,
    preventDefault() { prevented = true; }, ...values });
  return prevented;
}
assert.equal(wheel(), true);
assert.equal(scroller.scrollLeft, 100);
wheel({ deltaY: -40 });
assert.equal(scroller.scrollLeft, 60);
wheel({ deltaX: 30, deltaY: 2 });
assert.equal(scroller.scrollLeft, 90);
wheel({ deltaMode: 1, deltaY: 2 });
assert.equal(scroller.scrollLeft, 154);
wheel({ deltaMode: 2, deltaY: 1 });
assert.equal(scroller.scrollLeft, 354);
assert.equal(wheel({ ctrlKey: true }), false);
assert.equal(scroller.scrollLeft, 354);
assert.equal(wheel({ deltaY: 0 }), false);
scroller.scrollWidth = 200;
assert.equal(wheel(), false);
assert.equal(scroller.scrollLeft, 354);
assert.ok(code.includes("bindTabWheelScroll($('#tabbar'), $('#tabs'))"));
assert.ok(code.includes("bindTabWheelScroll($('#ai-chat-tabs'))"));
console.log('PASS: tab wheel directions, delta modes, trackpad, Ctrl and non-overflow');
