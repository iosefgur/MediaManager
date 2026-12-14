import { describe, expect, it } from 'vitest';

import { clampPan, clampScale, fitScale, logicalSize, minScale, toggleActual, zoomAbout, type View } from '../lib/fit';
import { anchoredScrollTop, clampThumb, THUMB_MAX, THUMB_MIN, wheelThumb } from '../lib/thumbSize';
import { buildRows } from '../lib/gridRows';

const box = { w: 1000, h: 600 };

describe('fit modes', () => {
  const wide = { w: 4000, h: 2000 };
  it('window shows the whole picture', () => {
    expect(fitScale('window', wide, box, false)).toBeCloseTo(0.25);
    expect(fitScale('window', { w: 1000, h: 3000 }, box, false)).toBeCloseTo(0.2);
  });
  it('never enlarges a small picture unless asked', () => {
    const small = { w: 200, h: 100 };
    expect(fitScale('window', small, box, false)).toBe(1);
    expect(fitScale('window', small, box, true)).toBe(5);
    expect(fitScale('fill', small, box, false)).toBe(1);
  });
  it('width, height and fill', () => {
    expect(fitScale('width', wide, box, false)).toBeCloseTo(0.25);
    expect(fitScale('height', wide, box, false)).toBeCloseTo(0.3);
    expect(fitScale('fill', wide, box, false)).toBeCloseTo(0.3);
    expect(fitScale('actual', wide, box, false)).toBe(1);
  });
  it('survives an empty box or picture', () => {
    expect(fitScale('window', { w: 0, h: 0 }, box, false)).toBe(1);
    expect(fitScale('window', wide, { w: 0, h: 0 }, false)).toBe(1);
  });
});

describe('zoom limits and pan', () => {
  const img = { w: 4000, h: 2000 };
  it('lets the user zoom well below fit size', () => {
    expect(minScale(img, box)).toBeLessThan(fitScale('window', img, box, false));
    expect(clampScale(0.0001, img, box)).toBe(minScale(img, box));
    expect(clampScale(100, img, box)).toBe(16);
  });
  it('centres a picture smaller than the box and limits a bigger one', () => {
    expect(clampPan({ x: 50, y: 50 }, 0.2, img, box)).toEqual({ x: 0, y: 0 });
    // 4000 * 0.5 = 2000 wide in a 1000 box: 500 each way. 2000 * 0.5 = 1000 high in 600: 200.
    expect(clampPan({ x: 900, y: -900 }, 0.5, img, box)).toEqual({ x: 500, y: -200 });
  });
  it('zooming keeps the point under the cursor in place', () => {
    const start = { scale: 0.5, x: 0, y: 0 };
    const focus = { x: 200, y: 100 };
    const next = zoomAbout(start, 1, focus, img, box);
    // The image point under the cursor: (focus - pos) / scale must not change.
    expect((focus.x - next.x) / next.scale).toBeCloseTo((focus.x - start.x) / start.scale);
    expect((focus.y - next.y) / next.scale).toBeCloseTo((focus.y - start.y) / start.scale);
    expect(next.fitted).toBe(false);
  });
  it('double-click goes to 100% at the point, and the next one back to fit', () => {
    const fitted: View = { scale: 0.25, x: 0, y: 0, fitted: true };
    const zoomed = toggleActual(fitted, 0.25, { x: 100, y: 0 }, img, box);
    expect(zoomed.scale).toBe(1);
    expect(zoomed.fitted).toBe(false);
    const back = toggleActual(zoomed, 0.25, { x: 0, y: 0 }, img, box);
    expect(back).toEqual({ scale: 0.25, x: 0, y: 0, fitted: true });
  });
  it('double-click on a photo that already shows at 100% stays fitted', () => {
    const v: View = { scale: 1, x: 0, y: 0, fitted: true };
    expect(toggleActual(v, 1, { x: 0, y: 0 }, { w: 400, h: 300 }, box).fitted).toBe(true);
  });
});

describe('logical size (orientation and preview/full switch)', () => {
  it('uses the size the server knows when the shape matches', () => {
    expect(logicalSize({ w: 1600, h: 1067 }, { w: 6000, h: 4000 })).toEqual({ w: 6000, h: 4000 });
  });
  it('turns the declared size for a photo shown rotated', () => {
    expect(logicalSize({ w: 1067, h: 1600 }, { w: 6000, h: 4000 })).toEqual({ w: 4000, h: 6000 });
  });
  it('falls back to the loaded size', () => {
    expect(logicalSize({ w: 1600, h: 900 }, { w: 6000, h: 4000 })).toEqual({ w: 1600, h: 900 });
    expect(logicalSize({ w: 1600, h: 900 }, null)).toEqual({ w: 1600, h: 900 });
  });
});

describe('Ctrl+wheel thumbnail size', () => {
  it('wheel up is larger, wheel down is smaller, one notch is one step', () => {
    expect(wheelThumb(200, -100).size).toBe(220);
    expect(wheelThumb(200, 100).size).toBe(180);
  });
  it('stays within the limits', () => {
    expect(wheelThumb(THUMB_MAX, -300).size).toBe(THUMB_MAX);
    expect(wheelThumb(THUMB_MIN, 300).size).toBe(THUMB_MIN);
    expect(clampThumb(5000)).toBe(THUMB_MAX);
    expect(clampThumb(3)).toBe(THUMB_MIN);
  });
  it('adds up small trackpad movements', () => {
    let size = 200;
    let carry = 0;
    for (let i = 0; i < 4; i++) ({ size, carry } = wheelThumb(size, -30, carry));
    expect(size).toBe(220);
    expect(carry).toBe(-20);
  });
  it('keeps the row under the pointer at the same place', () => {
    const items = Array.from({ length: 40 }, (_, i) => ({ id: i, taken_at: null })) as never[];
    const rows = buildRows(items, 4, false);
    // Photo 20 is in row 5; each row is 100 + 6.
    expect(anchoredScrollTop(rows, 20, 30, 100, 6, 44)).toBe(5 * 106 - 30);
    expect(anchoredScrollTop(rows, 0, 30, 100, 6, 44)).toBe(0);
  });
});
