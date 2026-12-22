import { t } from '../i18n/strings';
import { formatNumber } from './format';

/** What the title bar says about the size of the list. */
export type CountInfo =
  | { kind: 'total'; n: number; videos?: number }
  /** Ranked results: only the best N are shown. */
  | { kind: 'best'; n: number }
  /** Loaded so far; the list goes on while `more`. */
  | { kind: 'loaded'; n: number; more: boolean }
  /** Search results with a count from the server: `n` found (at least, if `min`), `shown` of them listed. */
  | { kind: 'found'; n: number; min: boolean; shown: number; videos?: number }
  | { kind: 'unknown' };

export const SEARCH_LIMIT = 500;

export function countInfo(p: { mode: 'browse' | 'duplicates' | 'similar'; search: boolean; total: number | null; loaded: number; more: boolean; videos?: number | null }): CountInfo {
  if (p.mode === 'similar') return { kind: 'best', n: p.loaded };
  if (p.mode === 'duplicates') return { kind: 'loaded', n: p.loaded, more: p.more };
  if (p.search) return p.loaded >= SEARCH_LIMIT ? { kind: 'best', n: p.loaded } : { kind: 'total', n: p.loaded };
  return p.total === null ? { kind: 'unknown' } : { kind: 'total', n: p.total, ...(p.videos !== null && p.videos !== undefined ? { videos: p.videos } : {}) };
}

/**
 * "120 photos" when there are no videos, "8 videos" when there are only videos, otherwise
 * "128 items, 8 of them videos". Without a video count the words are about photos, as before.
 */
export function itemsText(n: number, videos?: number): string {
  if (videos === undefined || videos <= 0) return n === 1 ? t('photoCount_one') : t('photosCount', { count: formatNumber(n) });
  if (videos >= n) return n === 1 ? t('videoCount_one') : t('videosCount', { count: formatNumber(n) });
  if (videos === 1) return t('itemsWithVideo_one', { count: formatNumber(n) });
  return t('itemsWithVideos', { count: formatNumber(n), videos: formatNumber(videos) });
}

export function countText(c: CountInfo | null): string {
  if (!c) return '';
  switch (c.kind) {
    case 'unknown':
      return t('countUnknown');
    case 'found': {
      const total = formatNumber(c.n) + (c.min ? '+' : '');
      if (c.n > c.shown) return t('countFoundBest', { shown: formatNumber(c.shown), total });
      if (c.min) return t('countPlus', { count: formatNumber(c.n) });
      return itemsText(c.n, c.videos);
    }
    case 'best':
      return t('countBest', { count: formatNumber(c.n) });
    case 'loaded':
      return c.more ? t('countPlus', { count: formatNumber(c.n) }) : c.n === 1 ? t('photoCount_one') : t('photosCount', { count: formatNumber(c.n) });
    case 'total':
      return itemsText(c.n, c.videos);
  }
}
