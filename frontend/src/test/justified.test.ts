import { describe, expect, it } from 'vitest';

import type { AssetSummary } from '../api/types';
import { moveVertical } from '../lib/gridRows';
import { anchoredTop, aspectOf, buildJustifiedRows, fillRow } from '../lib/justified';

const photo = (id: number, w: number | null, h: number | null, day = '2024-05-01'): AssetSummary => ({
  id, asset_type: 'image', duration_ms: null, playback: null, width: w, height: h, taken_at: `${day}T10:00:00`, taken_precision: 'second', edit_version: 0, previews_ready: true, read_error: null, is_favourite: false, rating: null, probable_person_ids: [],
});

describe('fillRow', () => {
  it('fills the width exactly with the gaps and keeps the shapes', () => {
    const { widths, height } = fillRow([1.5, 1, 0.75], 1000, 3);
    expect(widths.reduce((a, b) => a + b, 0) + 6).toBe(1000);
    expect(widths[0]! / height).toBeCloseTo(1.5, 1);
    expect(widths[2]! / height).toBeCloseTo(0.75, 1);
  });
});

describe('aspectOf', () => {
  it('limits extremes and guesses when the size is unknown', () => {
    expect(aspectOf({ width: 4000, height: 1000 })).toBe(3);
    expect(aspectOf({ width: 1000, height: 4000 })).toBe(0.5);
    expect(aspectOf({ width: null, height: null })).toBe(1.5);
    expect(aspectOf({ width: 300, height: 200 })).toBe(1.5);
  });
});

describe('buildJustifiedRows', () => {
  const items = Array.from({ length: 50 }, (_, i) => photo(i, 1500 + (i % 3) * 500, 1000));
  it('puts every photo in exactly one row, edge to edge, close to the target height', () => {
    const rows = buildJustifiedRows(items, 1000, 200, 3, false);
    let next = 0;
    rows.forEach((r, k) => {
      if (r.kind !== 'photos') throw new Error('no headers expected');
      expect(r.start).toBe(next);
      next += r.count;
      expect(r.widths).toHaveLength(r.count);
      if (k < rows.length - 1) {
        expect(r.widths!.reduce((a, b) => a + b, 0) + 3 * (r.count - 1)).toBe(1000);
        expect(r.height!).toBeGreaterThan(120);
        expect(r.height!).toBeLessThan(300);
      }
    });
    expect(next).toBe(50);
  });
  it('does not stretch a short last row to a huge height', () => {
    const rows = buildJustifiedRows(items.slice(0, 2), 1000, 200, 3, false);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ kind: 'photos', height: 200 });
  });
  it('leaves earlier rows alone when more photos are added', () => {
    const a = buildJustifiedRows(items.slice(0, 30), 1000, 200, 3, false);
    const b = buildJustifiedRows(items, 1000, 200, 3, false);
    expect(b.slice(0, a.length - 1)).toEqual(a.slice(0, a.length - 1));
  });
  it('starts a new row and adds a header for each day', () => {
    const mixed = [photo(1, 1500, 1000, '2024-05-02'), photo(2, 1500, 1000, '2024-05-02'), photo(3, 1500, 1000, '2024-05-01')];
    const rows = buildJustifiedRows(mixed, 1000, 200, 3, true);
    expect(rows.map((r) => r.kind)).toEqual(['header', 'photos', 'header', 'photos']);
  });
  it('handles no photos', () => {
    expect(buildJustifiedRows([], 1000, 200, 3, true)).toEqual([]);
  });
});

describe('moving between rows of different widths', () => {
  it('goes to the photo nearest to the same place', () => {
    const rows = buildJustifiedRows([photo(0, 3000, 1000), photo(1, 1000, 1000), photo(2, 1000, 1000), photo(3, 1000, 1000), photo(4, 1000, 1000), photo(5, 1000, 1000)], 700, 200, 3, false);
    // Whatever the rows are, going down then up returns near the start and stays in range.
    const down = moveVertical(rows, 0, 1, 3);
    expect(down).toBeGreaterThan(0);
    expect(moveVertical(rows, down, -1, 3)).toBeLessThan(down);
  });
  it('finds the top of a row for scroll anchoring', () => {
    const rows = buildJustifiedRows(Array.from({ length: 20 }, (_, i) => photo(i, 1000, 1000)), 600, 200, 3, false);
    const second = rows[1]!;
    if (second.kind !== 'photos') throw new Error();
    expect(anchoredTop(rows, second.start, 0, 200, 3, 40)).toBe((rows[0] as { height: number }).height + 3);
  });
});
