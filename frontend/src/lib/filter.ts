import type { AssetFilter } from '../api/types';

/** The server treats a checkbox that is false like one that is missing, so we never send false. */
const FLAGS = ['undated', 'favourite', 'unreadable'] as const;

export function normalizeFilter(filter: AssetFilter): AssetFilter {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(filter)) {
    if (value === undefined || value === null || value === '') continue;
    if (Array.isArray(value) && value.length === 0) continue;
    if ((FLAGS as readonly string[]).includes(key) && value === false) continue;
    // `all` is the server's default: it is the same as no condition.
    if (key === 'media_kind' && value === 'all') continue;
    out[key] = value;
  }
  return out as AssetFilter;
}

/** Stable text for comparing filters and building cache keys. */
export function filterKey(filter: AssetFilter): string {
  const clean = normalizeFilter(filter) as Record<string, unknown>;
  return JSON.stringify(Object.keys(clean).sort().map((k) => [k, clean[k]]));
}

export const DEFAULT_FILTER: AssetFilter = { versions: 'latest' };

/** True when the filter narrows the library beyond the defaults. */
export function isNarrowed(filter: AssetFilter): boolean {
  const clean = normalizeFilter(filter) as Record<string, unknown>;
  delete clean['include_subfolders'];
  if (clean['versions'] === 'latest') delete clean['versions'];
  return Object.keys(clean).length > 0;
}

/** Last day of a month as YYYY-MM-DD, without time zone surprises. */
export function monthRange(period: string): { taken_from: string; taken_to: string } {
  const [y, m] = period.split('-').map(Number) as [number, number];
  const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const mm = String(m).padStart(2, '0');
  return { taken_from: `${y}-${mm}-01`, taken_to: `${y}-${mm}-${String(last).padStart(2, '0')}` };
}

export function periodRange(period: string): { taken_from: string; taken_to: string } {
  if (/^\d{4}$/.test(period)) return { taken_from: `${period}-01-01`, taken_to: `${period}-12-31` };
  if (/^\d{4}-\d{2}$/.test(period)) return monthRange(period);
  return { taken_from: period, taken_to: period };
}
