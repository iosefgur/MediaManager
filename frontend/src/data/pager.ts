import { useCallback, useEffect, useRef, useState } from 'react';

import { ApiError, isAbort } from '../api/errors';
import { useAutoRetry } from './autoRetry';
import type { AssetStart, AssetSummary } from '../api/types';

export type PageStart = AssetStart;

export interface Page {
  items: AssetSummary[];
  /** For the page after the last item; null when nothing follows. */
  next: string | null;
  /** For the page before the first item; null when nothing precedes (always null for ranked lists). */
  prev: string | null;
}
/** `cursor` goes to one side of a page already read; `start` begins a new window elsewhere. Never both. */
export type FetchPage = (cursor: string | null, signal: AbortSignal, start?: PageStart) => Promise<Page>;

export interface Pager {
  items: AssetSummary[];
  loading: boolean;
  error: unknown;
  /** Something follows the last loaded photo (true until the first page is in). */
  hasMore: boolean;
  /** The photos belong to the current query and nothing is loading (false for one render after the query changes). */
  ready: boolean;
  /** Something precedes the first loaded photo: the loaded window does not start at the top of the list. */
  hasPrev: boolean;
  loadMore: () => void;
  loadPrev: () => void;
  /** Replace the window by the page at `start` (the top of the list without it). False if cancelled. Rejects on an error. */
  jump: (start?: PageStart) => Promise<boolean>;
  /** The query this pager currently serves (the `key` given to `usePager`). */
  key: string;
  /**
   * Replace the window by the page that begins at `assetId`, for the query `forKey` only. The page is applied at once
   * and only if the pager still serves `forKey`; quiet refreshes, loadMore and loadPrev wait for it. Resolves the
   * photos now in the window, or null if it was cancelled (another query, another jump). Rejects on a server error,
   * for instance `asset_not_in_list`.
   */
  showAt: (forKey: string, assetId: number) => Promise<AssetSummary[] | null>;
  /** Read forward until the end of the list or `cap` photos. */
  loadAll: (cap?: number) => Promise<void>;
  /** Counts up each time photos were added above the first one; `count` is how many (for keeping positions). */
  prepended: { tick: number; count: number };
  patch: (id: number, patch: Partial<AssetSummary>) => void;
  setItems: (update: (items: AssetSummary[]) => AssetSummary[]) => void;
  reload: () => void;
  /** Counts up whenever the whole window is replaced (new query, quiet reload, jump), not when it only grows or a photo changes. */
  windowEpoch: () => number;
}

const RELOAD_CAP = 5000;
export const LOAD_ALL_CAP = 5000;

interface Win {
  items: AssetSummary[];
  next: string | null;
  prev: string | null;
  loaded: boolean;
}
const EMPTY: Win = { items: [], next: null, prev: null, loaded: false };

/** Items of `more` that `have` does not hold yet, each once. */
function fresh(have: Iterable<AssetSummary>, more: AssetSummary[]): AssetSummary[] {
  const seen = new Set<number>();
  for (const i of have) seen.add(i.id);
  const out: AssetSummary[] = [];
  for (const i of more) {
    if (seen.has(i.id)) continue;
    seen.add(i.id);
    out.push(i);
  }
  return out;
}

/**
 * Cursor paging for one query, in both directions. `key` identifies the query; a new key starts over and
 * cancels the old requests. `refreshToken` reloads quietly: the old photos stay until the new ones are
 * ready, and the window keeps its first photo.
 */
export function usePager(key: string, fetchPage: FetchPage, refreshToken: number): Pager {
  const [win, setWin] = useState<Win>(EMPTY);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [manual, setManual] = useState(0);
  const [prepended, setPrepended] = useState({ tick: 0, count: 0 });

  const winRef = useRef<Win>(EMPTY);
  const fetchRef = useRef(fetchPage);
  fetchRef.current = fetchPage;
  /** The key of the latest render: `fetchRef` always belongs to it. */
  const keyNow = useRef(key);
  keyNow.current = key;
  const controller = useRef<AbortController | null>(null);
  const pending = useRef<Promise<unknown> | null>(null);
  const busy = useRef(false);
  const lastKey = useRef<string | null>(null);
  const epochRef = useRef(0);
  /** A jump is on its way: a quiet reload would cancel it and give an older answer, so it is skipped. */
  const jumping = useRef(false);

  const commit = useCallback((next: Win | ((w: Win) => Win)) => {
    if (typeof next !== 'function') epochRef.current++;
    winRef.current = typeof next === 'function' ? next(winRef.current) : next;
    setWin(winRef.current);
  }, []);

  /** Start an exclusive operation. A new one cancels the running one. */
  const begin = useCallback(() => {
    controller.current?.abort();
    jumping.current = false;
    const c = new AbortController();
    controller.current = c;
    busy.current = true;
    setLoading(true);
    return c;
  }, []);
  const finish = useCallback((c: AbortController) => {
    if (controller.current === c) {
      busy.current = false;
      pending.current = null;
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const isNew = lastKey.current !== key;
    lastKey.current = key;
    // The jump's page is newer than this reload would be; a new query still replaces it.
    if (!isNew && jumping.current && busy.current) return;
    const before = winRef.current;
    const wanted = isNew ? 0 : Math.min(before.items.length, RELOAD_CAP);
    let resumeAt = !isNew && before.prev !== null ? (before.items[0]?.id ?? null) : null;
    const mine = begin();
    setError(null);
    if (isNew) commit(EMPTY);
    const job = (async () => {
      try {
        let page: Page;
        try {
          page = await fetchRef.current(null, mine.signal, resumeAt !== null ? { asset_id: resumeAt } : undefined);
        } catch (e) {
          // The first photo of the window left the list: read from the top instead.
          if (resumeAt === null || !(e instanceof ApiError) || e.code !== 'asset_not_in_list') throw e;
          resumeAt = null;
          page = await fetchRef.current(null, mine.signal);
        }
        const collected = fresh([], page.items);
        let next = page.next;
        // A quiet reload reads on until it has as many photos as were on screen.
        while (!isNew && next !== null && collected.length < wanted) {
          const more = await fetchRef.current(next, mine.signal);
          collected.push(...fresh(collected, more.items));
          next = more.next;
        }
        if (mine.signal.aborted) return;
        commit({ items: collected, next, prev: page.prev, loaded: true });
      } catch (e) {
        if (!isAbort(e) && !mine.signal.aborted) setError(e);
      } finally {
        finish(mine);
      }
    })();
    pending.current = job;
    return () => mine.abort();
  }, [key, refreshToken, manual, begin, finish, commit]);

  const loadMoreAsync = useCallback(async () => {
    const w = winRef.current;
    if (busy.current || !w.loaded || w.next === null) return;
    const mine = begin();
    const job = (async () => {
      try {
        const page = await fetchRef.current(w.next, mine.signal);
        if (mine.signal.aborted) return;
        commit((old) => ({ ...old, items: [...old.items, ...fresh(old.items, page.items)], next: page.next }));
      } catch (e) {
        if (!isAbort(e) && !mine.signal.aborted) setError(e);
      } finally {
        finish(mine);
      }
    })();
    pending.current = job;
    await job;
  }, [begin, finish, commit]);

  const loadPrevAsync = useCallback(async () => {
    const w = winRef.current;
    if (busy.current || !w.loaded || w.prev === null) return;
    const mine = begin();
    const job = (async () => {
      try {
        const page = await fetchRef.current(w.prev, mine.signal);
        if (mine.signal.aborted) return;
        const added = fresh(winRef.current.items, page.items);
        commit((old) => ({ ...old, items: [...added, ...old.items], prev: page.prev }));
        if (added.length > 0) setPrepended((p) => ({ tick: p.tick + 1, count: added.length }));
      } catch (e) {
        if (!isAbort(e) && !mine.signal.aborted) setError(e);
      } finally {
        finish(mine);
      }
    })();
    pending.current = job;
    await job;
  }, [begin, finish, commit]);

  const loadMore = useCallback(() => void loadMoreAsync(), [loadMoreAsync]);
  const loadPrev = useCallback(() => void loadPrevAsync(), [loadPrevAsync]);

  /** Read the page at `start` and make it the window; the photos now in the window, or null if cancelled. */
  const replaceWindow = useCallback(
    (start: PageStart | undefined, forKey: string | null): Promise<AssetSummary[] | null> => {
      const mine = begin();
      jumping.current = true;
      const job = (async () => {
        try {
          const page = await fetchRef.current(null, mine.signal, start);
          if (mine.signal.aborted || (forKey !== null && keyNow.current !== forKey)) return null;
          setError(null);
          const items = fresh([], page.items);
          commit({ items, next: page.next, prev: page.prev, loaded: true });
          return items;
        } catch (e) {
          if (isAbort(e) || mine.signal.aborted) return null;
          throw e;
        } finally {
          if (controller.current === mine) jumping.current = false;
          finish(mine);
        }
      })();
      pending.current = job;
      return job;
    },
    [begin, finish, commit],
  );

  const jump = useCallback(async (start?: PageStart) => (await replaceWindow(start, null)) !== null, [replaceWindow]);

  const showAt = useCallback(
    async (forKey: string, assetId: number) => {
      // The effect of a new query has not run yet, or the pager serves another query: nothing to replace.
      if (keyNow.current !== forKey || lastKey.current !== forKey) return null;
      return replaceWindow({ asset_id: assetId }, forKey);
    },
    [replaceWindow],
  );

  const loadAll = useCallback(
    async (cap = LOAD_ALL_CAP) => {
      // Take turns with whatever is loading, then keep reading forward.
      for (let guard = 0; guard < 1000; guard++) {
        if (busy.current && pending.current) {
          await pending.current.catch(() => undefined);
          continue;
        }
        const w = winRef.current;
        if (!w.loaded || w.next === null || w.items.length >= cap) return;
        await loadMoreAsync();
        if (winRef.current.next === w.next) return; // no progress: an error or a cancel
      }
    },
    [loadMoreAsync],
  );

  const patch = useCallback(
    (id: number, change: Partial<AssetSummary>) => {
      commit((w) => ({ ...w, items: w.items.map((i) => (i.id === id ? { ...i, ...change } : i)) }));
    },
    [commit],
  );

  const setItems = useCallback(
    (update: (items: AssetSummary[]) => AssetSummary[]) => {
      commit((w) => ({ ...w, items: update(w.items) }));
    },
    [commit],
  );

  const reload = useCallback(() => setManual((n) => n + 1), []);
  const windowEpoch = useCallback(() => epochRef.current, []);
  useAutoRetry(error, loading, reload);

  return {
    items: win.items,
    loading,
    error,
    ready: !loading && lastKey.current === key && win.loaded,
    hasMore: !win.loaded || win.next !== null,
    hasPrev: win.loaded && win.prev !== null,
    loadMore,
    loadPrev,
    jump,
    key,
    showAt,
    loadAll,
    prepended,
    patch,
    setItems,
    reload,
    windowEpoch,
  };
}
