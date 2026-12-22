// MouseDispatch._measured: the points a dispatch is clamped to must hit-test
// inside the content. Gecko rounds a dispatched point to a device pixel
// (nsContentUtils::ToWidgetPoint) and hit-tests that pixel, so at a fractional
// scale a whole CSS pixel inside the content can round onto one that starts
// above its edge: the page then sees a mouseout and no ack arrives.
import assert from 'node:assert/strict';
import {test} from 'node:test';
import './gecko.mjs';

// MouseDispatch imports Helper.js and Timer.sys.mjs at load; snapping needs
// neither, so stand-ins are enough.
const importESModule = globalThis.ChromeUtils.importESModule;
globalThis.ChromeUtils.importESModule = url => {
  if (url === 'resource://gre/modules/juggler/Helper.js')
    return {Helper: class {}};
  if (url === 'resource://gre/modules/Timer.sys.mjs')
    return {setTimeout, clearTimeout};
  return importESModule(url);
};
const {MouseDispatch} = await import('../../additions/juggler/input/MouseDispatch.js');

// Gecko's scales are 60 app units over a whole number of app units per device
// pixel: 1.0526 is 60/57, a scale of 1 at ui.textScaleFactor 105.
const SCALES = [1, 60 / 57, 1.25, 60 / 52, 1.5, 60 / 37, 2];
// Linux identity under upstream's headless frame at 60/57 (measured on run
// 50514025495's build), then fractional edges of every kind.
const BOXES = [
  {left: 0, top: 84.94999694824219, width: 1824, height: 941},
  {left: 0.4, top: 85.5, width: 1280.3, height: 800.7},
  {left: 7.2, top: 101.6, width: 1536, height: 714.4},
  {left: 0, top: 85, width: 1280, height: 800},
];

// The device pixel Gecko hit-tests for a CSS point.
const device = (css, scale) => Math.round(css * scale);

test('the clamped edges of the content hit-test inside it at every scale', () => {
  for (const scale of SCALES) {
    for (const box of BOXES) {
      const dispatch = new MouseDispatch({devicePixelRatio: scale}, box);
      const near = dispatch.toAbsolute(-50, -50);
      const far = dispatch.toAbsolute(box.width + 50, box.height + 50);
      const what = JSON.stringify({scale, box, near, far});
      assert.ok(device(near.x, scale) >= box.left * scale, what);
      assert.ok(device(near.y, scale) >= box.top * scale, what);
      assert.ok(device(far.x, scale) < (box.left + box.width) * scale, what);
      assert.ok(device(far.y, scale) < (box.top + box.height) * scale, what);
      // And no further in than the first and last device pixels inside.
      assert.ok(device(near.y, scale) - 1 < box.top * scale, what);
      assert.ok(device(far.y, scale) + 1 >= (box.top + box.height) * scale, what);
    }
  }
});

test('at a scale of 1 the edges are the whole CSS pixels inside', () => {
  for (const box of BOXES) {
    const dispatch = new MouseDispatch({devicePixelRatio: 1}, box);
    const near = dispatch.toAbsolute(-50, -50);
    const far = dispatch.toAbsolute(box.width + 50, box.height + 50);
    const what = JSON.stringify({box, near, far});
    // === rather than deepEqual: an edge at 0 comes out -0, the same point.
    assert.ok(near.x === Math.ceil(box.left) && near.y === Math.ceil(box.top), what);
    assert.ok(far.x === Math.ceil(box.left + box.width) - 1 && far.y === Math.ceil(box.top + box.height) - 1, what);
  }
});

// The part of the browser the window shows is its .browserStack's rect. With nothing clipped that is
// the browser's own, so every point a dispatch can be clamped to is shown. Rounded to whole CSS pixels
// the clip lost the edge rows at a fractional scale: with the top at 85.5 (60/57), row 0 was not shown,
// so a curve's step there left the page a whole step away, 29 to 102px from the last mousemove.
function clippedBy(box, clip, scale) {
  const stack = {getBoundingClientRect: () => clip};
  const browser = {getBoundingClientRect: () => box, closest: () => stack};
  return new MouseDispatch({devicePixelRatio: scale}, box, {}, browser);
}

test('every point of an unclipped browser is shown at every scale', () => {
  for (const scale of SCALES) {
    for (const box of BOXES) {
      const dispatch = clippedBy(box, box, scale);
      for (const [x, y] of [[0, 0], [box.width - 0.01, 0], [0, box.height - 0.01], [box.width / 2, 0.4], [300, 300]])
        assert.ok(dispatch._isShown(x, y), JSON.stringify({scale, box, x, y}));
    }
  }
});

test('a point in a clipped band is not shown at any scale', () => {
  for (const scale of SCALES) {
    for (const box of BOXES) {
      const clip = {left: box.left, top: box.top + 20, width: box.width - 30, height: box.height - 60};
      const dispatch = clippedBy(box, clip, scale);
      for (const [x, y] of [[300, 0], [300, 18], [300, box.height - 1], [300, box.height - 38], [box.width - 28, 300]])
        assert.ok(!dispatch._isShown(x, y), JSON.stringify({scale, box, x, y}));
      for (const [x, y] of [[300, 22], [300, box.height - 42], [box.width - 32, 300]])
        assert.ok(dispatch._isShown(x, y), JSON.stringify({scale, box, x, y}));
    }
  }
});
