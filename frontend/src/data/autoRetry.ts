import { useEffect, useRef } from 'react';

import { ApiError } from '../api/errors';
import { useLive } from '../state/events';

/** How long to wait before the one automatic retry when the live connection is already open. */
export const RETRY_AFTER_MS = 2000;

export const isNetworkError = (e: unknown): boolean => e instanceof ApiError && e.code === 'network';

/**
 * A load that failed with a network error is tried once more by itself: at once when the live
 * connection comes back, or after about 2 s when it is already open (the request may only have met a
 * connection the server was closing). Only one automatic retry per failure series: after a successful
 * load (no error, nothing loading) it is allowed again. Other errors, and a retry that fails again,
 * stay on screen with "Try again".
 */
export function useAutoRetry(error: unknown, loading: boolean, retry: () => void): void {
  const connection = useLive((s) => s.connection);
  const used = useRef(false);
  const last = useRef(connection);
  const retryRef = useRef(retry);
  retryRef.current = retry;

  useEffect(() => {
    if (!error && !loading) used.current = false;
  }, [error, loading]);

  useEffect(() => {
    const came = last.current !== 'live' && connection === 'live';
    last.current = connection;
    if (!isNetworkError(error) || loading || used.current) return;
    if (connection !== 'live') return;
    const timer = setTimeout(
      () => {
        if (used.current) return;
        used.current = true;
        retryRef.current();
      },
      came ? 0 : RETRY_AFTER_MS,
    );
    return () => clearTimeout(timer);
  }, [error, loading, connection]);
}
