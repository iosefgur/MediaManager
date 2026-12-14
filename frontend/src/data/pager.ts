import { useCallback, useEffect, useRef, useState } from 'react';

import { isAbort } from '../api/errors';
import type { AssetSummary } from '../api/types';

export interface Page {
  items: AssetSummary[];
  next: string | null;
}
export type FetchPage = (cursor: string | null, signal: AbortSignal) => Promise<Page>;

export interface Pager {
  items: AssetSummary[];
  loading: boolean;
  error: unknown;
  hasMore: boolean;
  loadMore: () => void;
  patch: (id: number, patch: Partial<AssetSummary>) => void;
  setItems: (update: (items: AssetSummary[]) => AssetSummary[]) => void;
  reload: () => void;
}

const RELOAD_CAP = 5000;

/**
 * Cursor paging for one query. `key` identifies the query; a new key starts over and cancels the
 * old requests. `refreshToken` reloads quietly: the old photos stay until the new ones are ready.
 */
export function usePager(key: string, fetchPage: FetchPage, refreshToken: number): Pager {
  const [items, setItemsState] = useState<AssetSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [manual, setManual] = useState(0);

  const fetchRef = useRef(fetchPage);
  fetchRef.current = fetchPage;
  const controller = useRef<AbortController | null>(null);
  const busy = useRef(false);
  const lastKey = useRef<string | null>(null);
  const itemsRef = useRef(items);
  itemsRef.current = items;

  useEffect(() => {
    const fresh = lastKey.current !== key;
    lastKey.current = key;
    const wanted = fresh ? 0 : Math.min(itemsRef.current.length, RELOAD_CAP);
    controller.current?.abort();
    const mine = new AbortController();
    controller.current = mine;
    busy.current = true;
    setLoading(true);
    setError(null);
    if (fresh) {
      setItemsState([]);
      setCursor(null);
      setDone(false);
    }
    void (async () => {
      try {
        const collected: AssetSummary[] = [];
        let next: string | null = null;
        let finished = false;
        do {
          const page = await fetchRef.current(next, mine.signal);
          collected.push(...page.items);
          next = page.next;
          finished = next === null;
          // On a quiet reload, show the first page at once only when starting fresh.
          if (fresh) break;
        } while (!finished && collected.length < wanted);
        if (mine.signal.aborted) return;
        setItemsState(collected);
        setCursor(next);
        setDone(finished);
      } catch (e) {
        if (!isAbort(e) && !mine.signal.aborted) setError(e);
      } finally {
        if (controller.current === mine) {
          busy.current = false;
          setLoading(false);
        }
      }
    })();
    return () => mine.abort();
  }, [key, refreshToken, manual]);

  const loadMore = useCallback(() => {
    if (busy.current || done || cursor === null) return;
    const mine = new AbortController();
    controller.current = mine;
    busy.current = true;
    setLoading(true);
    void (async () => {
      try {
        const page = await fetchRef.current(cursor, mine.signal);
        if (mine.signal.aborted) return;
        setItemsState((old) => {
          const seen = new Set(old.map((i) => i.id));
          return [...old, ...page.items.filter((i) => !seen.has(i.id))];
        });
        setCursor(page.next);
        setDone(page.next === null);
      } catch (e) {
        if (!isAbort(e) && !mine.signal.aborted) setError(e);
      } finally {
        if (controller.current === mine) {
          busy.current = false;
          setLoading(false);
        }
      }
    })();
  }, [cursor, done]);

  const patch = useCallback((id: number, change: Partial<AssetSummary>) => {
    setItemsState((old) => old.map((i) => (i.id === id ? { ...i, ...change } : i)));
  }, []);

  const setItems = useCallback((update: (items: AssetSummary[]) => AssetSummary[]) => {
    setItemsState(update);
  }, []);

  const reload = useCallback(() => setManual((n) => n + 1), []);

  return { items, loading, error, hasMore: !done, loadMore, patch, setItems, reload };
}
