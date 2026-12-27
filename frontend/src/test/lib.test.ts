import { describe, expect, it, vi } from 'vitest';

import type { AssetSummary } from '../api/types';
import { filterKey, isNarrowed, monthRange, normalizeFilter, periodRange } from '../lib/filter';
import { baseName, formatTaken } from '../lib/format';
import { buildRows, columnsFor, moveVertical, rowIndexOf } from '../lib/gridRows';
import { chunks } from '../lib/chunks';
import { t } from '../i18n/strings';

const asset = (id: number, taken_at: string | null): AssetSummary => ({
  id,
  asset_type: 'image', duration_ms: null,
  playback: null,
  width: 1,
  height: 1,
  taken_at,
  taken_precision: taken_at ? 'day' : null,
  edit_version: 0,
  previews_ready: true,
  read_error: null,
  is_favourite: false,
  rating: null,
  probable_person_ids: [],
});

describe('filter', () => {
  it('never sends a checkbox that is false, but keeps has_location=false', () => {
    const f = normalizeFilter({ undated: false, favourite: false, unreadable: false, has_location: false, tag_ids: [], camera_model: '' });
    expect(f).toEqual({ has_location: false });
  });
  it('keeps true flags and Hebrew text', () => {
    expect(normalizeFilter({ favourite: true, camera_model: 'קנון' })).toEqual({ favourite: true, camera_model: 'קנון' });
  });
  it('makes the same key whatever the key order', () => {
    expect(filterKey({ favourite: true, min_rating: 3 })).toBe(filterKey({ min_rating: 3, favourite: true }));
    expect(filterKey({ favourite: false })).toBe(filterKey({}));
  });
  it('knows when a filter narrows the library', () => {
    expect(isNarrowed({ versions: 'latest' })).toBe(false);
    expect(isNarrowed({ versions: 'latest', include_subfolders: true })).toBe(false);
    expect(isNarrowed({ versions: 'all' })).toBe(true);
    expect(isNarrowed({ folder_id: 4 })).toBe(true);
  });
  it('computes month and year ranges', () => {
    expect(monthRange('2024-02')).toEqual({ taken_from: '2024-02-01', taken_to: '2024-02-29' });
    expect(periodRange('2023')).toEqual({ taken_from: '2023-01-01', taken_to: '2023-12-31' });
    expect(periodRange('2023-07-15')).toEqual({ taken_from: '2023-07-15', taken_to: '2023-07-15' });
  });
});

describe('grid rows', () => {
  const items = [asset(1, '2024-01-02T10:00:00'), asset(2, '2024-01-02T11:00:00'), asset(3, '2024-01-02T12:00:00'), asset(4, '2024-01-01T09:00:00'), asset(5, null)];
  it('adds a header at each day change and wraps rows', () => {
    const rows = buildRows(items, 2, true);
    expect(rows.map((r) => r.kind)).toEqual(['header', 'photos', 'photos', 'header', 'photos', 'header', 'photos']);
    expect(rows[1]).toMatchObject({ start: 0, count: 2 });
    expect(rows[2]).toMatchObject({ start: 2, count: 1 });
  });
  it('has no headers when not grouped', () => {
    expect(buildRows(items, 3, false).every((r) => r.kind === 'photos')).toBe(true);
  });
  it('moves up and down keeping the column', () => {
    const rows = buildRows(items, 2, true);
    expect(moveVertical(rows, 1, 1)).toBe(2);
    expect(moveVertical(rows, 2, 1)).toBe(3);
    expect(moveVertical(rows, 3, -1)).toBe(2);
    expect(moveVertical(rows, 0, -1)).toBe(0);
    expect(moveVertical(rows, 4, 1)).toBe(4);
    expect(rowIndexOf(rows, 3)).toBe(4);
  });
  it('computes columns', () => {
    expect(columnsFor(1000, 200, 6)).toBe(4);
    expect(columnsFor(50, 200, 6)).toBe(1);
  });
  it('lays out 100,000 photos quickly', () => {
    const many = Array.from({ length: 100_000 }, (_, i) => asset(i + 1, `2024-01-${String((i % 28) + 1).padStart(2, '0')}T00:00:00`));
    const start = performance.now();
    const rows = buildRows(many, 8, true);
    expect(rows.length).toBeGreaterThan(12_000);
    expect(performance.now() - start).toBeLessThan(1500);
  });
});

describe('format', () => {
  it('shows only as much date as is known', () => {
    expect(formatTaken('2014-07-19T00:00:00', 'year')).toBe('2014');
    expect(formatTaken('2014-07-19T00:00:00', 'month')).toBe('July 2014');
    expect(formatTaken('2014-07-19T00:00:00', 'day')).toBe('July 19, 2014');
    expect(formatTaken(null, null)).toBe(t('infoDateUnknown'));
  });
  it('takes the last part of a path with Hebrew names', () => {
    expect(baseName('2022/טיול בצפון/תמונה_01.jpg')).toBe('תמונה_01.jpg');
  });
  it('splits lists', () => {
    expect(chunks([1, 2, 3, 4, 5], 2)).toEqual([[1, 2], [3, 4], [5]]);
  });
  it('fills string placeholders', () => {
    expect(t('photosCount', { count: 5 })).toBe('5 photos');
    vi.restoreAllMocks();
  });
});
