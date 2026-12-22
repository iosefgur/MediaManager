import { useEffect, useState } from 'react';

import { api, call } from '../api/client';
import { isAbort } from '../api/errors';
import type { AssetFilter } from '../api/types';
import { useAutoRetry } from './autoRetry';
import { filterKey, normalizeFilter } from '../lib/filter';

export interface TimelineData {
  buckets: { period: string; count: number }[];
  undated: number;
  /** Buckets plus undated: the number of photos the list holds. */
  total: number;
  /** The videos among `total`. */
  videos?: number;
}

export function sumTimeline(buckets: { period: string; count: number; video_count?: number }[], undated: number, undatedVideos = 0): TimelineData {
  return {
    buckets: buckets.map((b) => ({ period: b.period, count: b.count })),
    undated,
    total: buckets.reduce((n, b) => n + b.count, undated),
    videos: buckets.reduce((n, b) => n + (b.video_count ?? 0), undatedVideos),
  };
}

/**
 * Photo counts per month for the filter of the list (nothing is left out), for the title bar's total and
 * the date strip. Null while the first answer is on its way; a failure also gives null.
 */
export function useTimeline(filter: AssetFilter, enabled: boolean, epoch: number): TimelineData | null {
  const [data, setData] = useState<{ key: string; value: TimelineData } | null>(null);
  const key = filterKey(filter);
  const [failure, setFailure] = useState<unknown>(null);
  const [again, setAgain] = useState(0);
  useAutoRetry(failure, false, () => setAgain((n) => n + 1));

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    call(api.POST('/assets/timeline', { body: { filter: normalizeFilter(filter), group_by: 'month' }, signal: controller.signal }))
      .then((r) => {
        setFailure(null);
        setData({ key, value: sumTimeline(r.buckets, r.undated_count, r.undated_video_count) });
      })
      .catch((e) => {
        if (!isAbort(e)) {
          setData(null);
          setFailure(e);
        }
      });
    return () => controller.abort();
    // `filter` is represented by `key`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, enabled, epoch, again]);

  return enabled && data && data.key === key ? data.value : null;
}
