import { beforeEach, describe, expect, it, vi } from 'vitest';

import { NavHistory } from '../lib/navHistory';
import { INTERVALS, playOrder, stepPosition } from '../lib/slideshow';
import { useBrowse } from '../state/browse';
import { goBack, goForward, snapshotKey, startNavHistory, useNav } from '../state/nav';
import { DEFAULT_FILTER } from '../lib/filter';

describe('NavHistory', () => {
  it('goes back and forward and drops the forward part on a new place', () => {
    const h = new NavHistory<string>(100, 0);
    h.record('a', 'a', 0, 0);
    h.record('b', 'b', 1000, 10);
    h.record('c', 'c', 2000, 20);
    expect(h.back(30)?.snapshot).toBe('b');
    expect(h.back(0)?.snapshot).toBe('a');
    expect(h.canBack).toBe(false);
    expect(h.forward(0)?.snapshot).toBe('b');
    h.record('d', 'd', 3000, 0);
    expect(h.canForward).toBe(false);
    expect(h.back(0)?.snapshot).toBe('b');
  });
  it('remembers the scroll of the place that was left', () => {
    const h = new NavHistory<string>();
    h.record('a', 'a', 0, 0);
    h.record('b', 'b', 5000, 777);
    expect(h.back(5)?.scroll).toBe(777);
    expect(h.forward(123)?.scroll).toBe(5);
    expect(h.back(0)?.scroll).toBe(123);
  });
  it('merges quick changes into one entry', () => {
    const h = new NavHistory<string>(100, 700);
    h.record('start', 's', 0, 0);
    for (let i = 1; i <= 10; i++) h.record(`typing${i}`, `t${i}`, 5000 + i * 100, 0);
    expect(h.size).toBe(2);
    expect(h.current()?.snapshot).toBe('t10');
    expect(h.back(0)?.snapshot).toBe('s');
  });
  it('does not merge changes that are far apart, and ignores the same place', () => {
    const h = new NavHistory<string>(100, 700);
    h.record('a', 'a', 0, 0);
    h.record('b', 'b', 5000, 0);
    h.record('c', 'c', 9000, 0);
    expect(h.record('c', 'c', 9500, 0)).toBe(false);
    expect(h.size).toBe(3);
  });
  it('caps the length', () => {
    const h = new NavHistory<number>(100, 0);
    for (let i = 0; i < 250; i++) h.record(String(i), i, i * 1000, 0);
    expect(h.size).toBe(100);
    expect(h.current()?.snapshot).toBe(249);
  });
});

describe('navigation history in the app', () => {
  let stop: () => void;
  let clock = 0;
  const later = () => (clock += 2000);
  beforeEach(() => {
    stop?.();
    useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse' });
    useNav.setState({ viewerId: null, pendingScroll: null });
    clock = 1_000_000;
    vi.spyOn(Date, 'now').mockImplementation(() => clock);
    stop = startNavHistory();
  });

  it('records folder, search and viewer changes, and restores them', () => {
    const a = useBrowse.getState().filter;
    later();
    useBrowse.getState().patchFilter({ folder_id: 7 });
    expect(useNav.getState().canBack).toBe(true);
    later();
    useNav.getState().setViewer(42);
    goBack();
    expect(useNav.getState().viewerId).toBe(null);
    expect(useBrowse.getState().filter.folder_id).toBe(7);
    goBack();
    expect(useBrowse.getState().filter).toEqual(a);
    expect(useNav.getState().canForward).toBe(true);
    goForward();
    goForward();
    expect(useNav.getState().viewerId).toBe(42);
    stop();
  });

  it('restoring does not add entries', () => {
    useBrowse.getState().patchFilter({ folder_id: 1 });
    goBack();
    expect(useNav.getState().canBack).toBe(false);
    expect(useNav.getState().canForward).toBe(true);
    stop();
  });

  it('keys ignore thumbnail size and zoom because they are not in the snapshot', () => {
    const base = { filter: DEFAULT_FILTER, sort: 'taken_desc' as const, search: '', mode: 'browse' as const, viewerId: null };
    expect(snapshotKey(base)).toBe(snapshotKey({ ...base, filter: { versions: 'latest', media_kind: 'image' } }));
    expect(snapshotKey(base)).not.toBe(snapshotKey({ ...base, viewerId: 3 }));
  });
});

describe('slideshow order', () => {
  it('keeps the order or shuffles every photo exactly once', () => {
    expect(playOrder(4, false)).toEqual([0, 1, 2, 3]);
    let n = 0;
    const order = playOrder(6, true, () => (n++ % 10) / 10);
    expect([...order].sort()).toEqual([0, 1, 2, 3, 4, 5]);
  });
  it('steps with and without looping', () => {
    expect(stepPosition(2, 3, 1, true)).toBe(0);
    expect(stepPosition(2, 3, 1, false)).toBeNull();
    expect(stepPosition(0, 3, -1, true)).toBe(2);
    expect(stepPosition(0, 3, -1, false)).toBeNull();
    expect(stepPosition(0, 0, 1, true)).toBeNull();
    expect(INTERVALS).toEqual([3, 5, 10, 20]);
  });
});
