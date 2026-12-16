import { useCallback, useEffect, useRef, useState } from 'react';

import { isAbort } from '../api/errors';
import { useAutoRetry } from './autoRetry';

/** Fetch something when `deps` change; cancels the old request. */
export function useRemote<T>(fetcher: (signal: AbortSignal) => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [n, setN] = useState(0);
  const ref = useRef(fetcher);
  ref.current = fetcher;

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    ref.current(controller.signal)
      .then((value) => {
        setData(value);
        setError(null);
      })
      .catch((e) => {
        if (!isAbort(e)) setError(e);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, n]);

  const reload = useCallback(() => setN((x) => x + 1), []);
  useAutoRetry(error, loading, reload);
  return { data, error, loading, reload };
}
