import { formatDay, formatMonthYear } from './format';

const YEAR = /^\d{4}$/;
const PART = /^\d{1,2}$/;

/** Year, month and day as numbers when the whole trail is exactly year, year/month or year/month/day. */
export function trailDate(trail: string[]): { y: number; m?: number; d?: number } | null {
  if (trail.length < 2 || trail.length > 3) return null;
  if (!YEAR.test(trail[0]!) || !trail.slice(1).every((x) => PART.test(x))) return null;
  const y = Number(trail[0]);
  const m = Number(trail[1]);
  if (m < 1 || m > 12) return null;
  if (trail.length === 2) return { y, m };
  const d = Number(trail[2]);
  const real = new Date(Date.UTC(y, m - 1, d));
  if (d < 1 || real.getUTCMonth() !== m - 1) return null;
  return { y, m, d };
}

/**
 * The title for a chosen folder. Only names that are exactly year / month / day numbers forming a valid
 * date become a date; every other name is shown as it is.
 */
export function folderTitleText(trail: string[], fallback: string): string {
  const own = trail[trail.length - 1];
  if (own === undefined) return fallback;
  const date = trailDate(trail);
  if (date?.d !== undefined) return formatDay(`${date.y}-${String(date.m).padStart(2, '0')}-${String(date.d).padStart(2, '0')}`);
  if (date?.m !== undefined) return formatMonthYear(date.y, date.m);
  return own;
}

interface Node {
  id: number;
  name: string;
}

/**
 * The tree row to highlight for a day while the grid follows scrolling: the folder below the chosen one
 * whose year / month / day names match the day, or the nearest expanded-or-visible ancestor of it.
 * Returns null when nothing below the chosen folder matches.
 */
export function followRowId(
  trail: string[],
  selectedId: number,
  day: string,
  childrenOf: (id: number) => Node[] | undefined,
  isOpen: (id: number) => boolean,
): number | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  if (!m) return null;
  const parts = [Number(m[1]), Number(m[2]), Number(m[3])];
  let k = 0;
  if (trail.length > 0 && YEAR.test(trail[0]!)) {
    if (trail.length > 3) return null;
    for (let i = 0; i < trail.length; i++) {
      if (!(i === 0 ? YEAR : PART).test(trail[i]!) || Number(trail[i]) !== parts[i]) return null;
    }
    k = trail.length;
  }
  let found: number | null = null;
  let at = selectedId;
  for (let i = k; i < 3; i++) {
    if (!isOpen(at)) break;
    const child = (childrenOf(at) ?? []).find((c) => (i === 0 ? YEAR : PART).test(c.name) && Number(c.name) === parts[i]);
    if (!child) break;
    found = child.id;
    at = child.id;
  }
  return found;
}
