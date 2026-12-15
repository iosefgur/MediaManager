import type { AssetSort } from '../api/types';

export interface StripYear {
  year: string;
  count: number;
  months: { period: string; count: number }[];
}

/** Years (and their months) in the order of the sort: newest first for `taken_desc`, oldest first for `taken_asc`. */
export function buildStrip(buckets: { period: string; count: number }[], sort: AssetSort): StripYear[] {
  const map = new Map<string, StripYear>();
  for (const b of buckets) {
    if (b.count <= 0) continue;
    const year = b.period.slice(0, 4);
    const entry = map.get(year) ?? { year, count: 0, months: [] };
    entry.count += b.count;
    entry.months.push(b);
    map.set(year, entry);
  }
  const dir = sort === 'taken_asc' ? 1 : -1;
  const years = [...map.values()].sort((a, b) => dir * a.year.localeCompare(b.year));
  for (const y of years) y.months.sort((a, b) => dir * a.period.localeCompare(b.period));
  return years;
}

/** The year and month of the day at the top of the grid; both null for undated photos or no position. */
export function currentOf(topDay: string | null): { year: string | null; month: string | null; undated: boolean } {
  if (topDay === null) return { year: null, month: null, undated: false };
  if (topDay === 'undated') return { year: null, month: null, undated: true };
  return { year: topDay.slice(0, 4), month: topDay.slice(0, 7), undated: false };
}

export const LABEL_MIN_PX = 18;
export const MONTH_PX = 20;

/** Every how many years a label is shown so labels do not overlap: 1 when each year has room for its own. */
export function labelStep(height: number, count: number): number {
  if (count <= 0 || height <= 0) return 1;
  return Math.max(1, Math.ceil(LABEL_MIN_PX / (height / count)));
}

/** Room enough to show every year's months inline: 12 months and the label for each year. */
export function monthsFit(height: number, count: number, monthsPerYear = 12): boolean {
  return count > 0 && height / count >= monthsPerYear * MONTH_PX + LABEL_MIN_PX;
}
