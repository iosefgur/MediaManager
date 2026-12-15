import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { ApiError } from '../api/errors';
import type { AssetSummary } from '../api/types';
import { usePager, type FetchPage, type Page, type PageStart } from '../data/pager';

const asset = (id: number): AssetSummary =>
  ({ id, asset_type: 'image', width: 10, height: 10, taken_at: null, taken_precision: null, edit_version: 0, previews_ready: true, read_error: null, is_favourite: false, rating: null }) as AssetSummary;

/** A list of photos 1..total, read in pages like the server does: `n:i` is the page after, `p:i` the page before. */
function server(total = 1000, size = 50, missing = new Set<number>()) {
  const calls: { cursor: string | null; start?: PageStart }[] = [];
  const at = (from: number, to: number): Page => {
    const a = Math.max(0, from);
    return { items: Array.from({ length: Math.max(0, to - a) }, (_, i) => asset(a + i + 1)), next: to < total ? `n:${to}` : null, prev: a > 0 ? `p:${a}` : null };
  };
  const fetchPage: FetchPage = async (cursor, _signal, start) => {
    calls.push({ cursor, ...(start ? { start } : {}) });
    if (cursor) {
      const [dir, n] = cursor.split(':');
      const i = Number(n);
      return dir === 'n' ? at(i, Math.min(total, i + size)) : at(Math.max(0, i - size), i);
    }
    if (!start) return at(0, size);
    if ('asset_id' in start) {
      if (start.asset_id > total || missing.has(start.asset_id)) throw new ApiError('asset_not_in_list', 404, 'no');
      return at(start.asset_id - 1, Math.min(total, start.asset_id - 1 + size));
    }
    if ('at' in start && start.at === 'end') return at(total - size, total);
    if ('period' in start) return at(500, 500 + size);
    return at(total - 10, total);
  };
  return { fetchPage, calls };
}
const ids = (items: AssetSummary[]) => items.map((i) => i.id);

describe('usePager in both directions', () => {
  it('starts at the top without a previous page, then reads forward', async () => {
    const s = server();
    const { result } = renderHook(() => usePager('k', s.fetchPage, 0));
    await waitFor(() => expect(result.current.ready).toBe(true));
    expect(result.current.hasPrev).toBe(false);
    expect(result.current.hasMore).toBe(true);
    act(() => result.current.loadMore());
    await waitFor(() => expect(result.current.items.length).toBe(100));
    expect(s.calls.map((c) => c.cursor)).toEqual([null, 'n:50']);
  });

  it('jumps to a photo, then reads the page before it and reports how many were added above', async () => {
    const s = server();
    const { result } = renderHook(() => usePager('k', s.fetchPage, 0));
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      expect(await result.current.jump({ asset_id: 500 })).toBe(true);
    });
    expect(result.current.items[0]!.id).toBe(500);
    expect(result.current.hasPrev).toBe(true);
    expect(result.current.prepended.tick).toBe(0);
    act(() => result.current.loadPrev());
    await waitFor(() => expect(result.current.prepended.tick).toBe(1));
    expect(result.current.prepended.count).toBe(50);
    expect(ids(result.current.items).slice(0, 2)).toEqual([450, 451]);
    expect(result.current.items.length).toBe(100);
    // Everything above is read in the end, and then nothing is left above.
    for (let n = 0; n < 12; n++) {
      await act(async () => result.current.loadPrev());
      await waitFor(() => expect(result.current.loading).toBe(false));
    }
    expect(result.current.hasPrev).toBe(false);
    expect(result.current.items[0]!.id).toBe(1);
    expect(new Set(ids(result.current.items)).size).toBe(result.current.items.length);
  });

  it('drops photos that are already listed when a page repeats them', async () => {
    const base = server();
    const fetchPage: FetchPage = async (cursor, signal, start) => {
      const page = await base.fetchPage(cursor, signal, start);
      // A photo moved between two requests and shows up on both pages.
      return cursor === 'n:50' ? { ...page, items: [asset(50), ...page.items] } : page;
    };
    const { result } = renderHook(() => usePager('k', fetchPage, 0));
    await waitFor(() => expect(result.current.ready).toBe(true));
    act(() => result.current.loadMore());
    await waitFor(() => expect(result.current.items.length).toBe(100));
    expect(new Set(ids(result.current.items)).size).toBe(100);
  });

  it('jumps to the real end and back to the real top', async () => {
    const s = server();
    const { result } = renderHook(() => usePager('k', s.fetchPage, 0));
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => void (await result.current.jump({ at: 'end' })));
    expect(result.current.items.at(-1)!.id).toBe(1000);
    expect(result.current.hasMore).toBe(false);
    expect(result.current.hasPrev).toBe(true);
    await act(async () => void (await result.current.jump()));
    expect(result.current.items[0]!.id).toBe(1);
    expect(result.current.hasPrev).toBe(false);
    expect(result.current.hasMore).toBe(true);
  });

  it('loadAll reads on to the end, up to a cap', async () => {
    const s = server(230, 50);
    const { result } = renderHook(() => usePager('k', s.fetchPage, 0));
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => result.current.loadAll());
    expect(result.current.items.length).toBe(230);
    expect(result.current.hasMore).toBe(false);
    const b = server(1000, 50);
    const capped = renderHook(() => usePager('c', b.fetchPage, 0));
    await waitFor(() => expect(capped.result.current.ready).toBe(true));
    await act(async () => capped.result.current.loadAll(120));
    expect(capped.result.current.items.length).toBe(150);
  });

  it('keeps the first photo of the window in a quiet reload, and as many photos as were shown', async () => {
    const s = server();
    const { result, rerender } = renderHook(({ n }) => usePager('k', s.fetchPage, n), { initialProps: { n: 0 } });
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => void (await result.current.jump({ asset_id: 500 })));
    act(() => result.current.loadMore());
    await waitFor(() => expect(result.current.items.length).toBe(100));
    s.calls.length = 0;
    rerender({ n: 1 });
    expect(result.current.items.length).toBe(100);
    await waitFor(() => expect(s.calls.length).toBeGreaterThan(1));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(s.calls[0]).toEqual({ cursor: null, start: { asset_id: 500 } });
    expect(result.current.items[0]!.id).toBe(500);
    expect(result.current.items.length).toBe(100);
    expect(result.current.hasPrev).toBe(true);
  });

  it('reads from the top when the first photo of the window left the list', async () => {
    const gone = new Set<number>();
    const s = server(1000, 50, gone);
    const { result, rerender } = renderHook(({ n }) => usePager('k', s.fetchPage, n), { initialProps: { n: 0 } });
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => void (await result.current.jump({ asset_id: 500 })));
    gone.add(500);
    rerender({ n: 1 });
    await waitFor(() => expect(result.current.items[0]?.id).toBe(1));
    expect(result.current.hasPrev).toBe(false);
    expect(result.current.error).toBeNull();
  });

  it('ignores a slow answer that a jump replaced', async () => {
    let release: (p: Page) => void = () => undefined;
    const base = server();
    let slow = false;
    const fetchPage: FetchPage = (cursor, signal, start) => {
      if (slow && cursor === 'n:50') return new Promise<Page>((resolve) => (release = resolve));
      return base.fetchPage(cursor, signal, start);
    };
    const { result } = renderHook(() => usePager('k', fetchPage, 0));
    await waitFor(() => expect(result.current.ready).toBe(true));
    slow = true;
    act(() => result.current.loadMore());
    await act(async () => void (await result.current.jump({ at: 'end' })));
    await act(async () => release({ items: [asset(51)], next: null, prev: null }));
    expect(ids(result.current.items).includes(51)).toBe(false);
    expect(result.current.items.at(-1)!.id).toBe(1000);
  });

  it('rejects a jump to a photo the list does not hold and keeps what is on screen', async () => {
    const s = server(100, 50, new Set([7]));
    const { result } = renderHook(() => usePager('k', s.fetchPage, 0));
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      await expect(result.current.jump({ asset_id: 7 })).rejects.toMatchObject({ code: 'asset_not_in_list' });
    });
    expect(result.current.items.length).toBe(50);
    expect(result.current.loading).toBe(false);
  });

  it('is not ready for the first render after the query changes', async () => {
    const s = server();
    const { result, rerender } = renderHook(({ k }) => usePager(k, s.fetchPage, 0), { initialProps: { k: 'a' } });
    await waitFor(() => expect(result.current.ready).toBe(true));
    rerender({ k: 'b' });
    expect(result.current.ready).toBe(false);
    await waitFor(() => expect(result.current.ready).toBe(true));
  });

  it('shows an error and stops loading when a page fails', async () => {
    const fetchPage: FetchPage = async () => {
      throw new ApiError('internal_error', 500, 'x');
    };
    const { result } = renderHook(() => usePager('k', fetchPage, 0));
    await waitFor(() => expect(result.current.error).toBeTruthy());
    expect(result.current.loading).toBe(false);
  });
});
