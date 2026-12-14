import type { AssetSummary } from '../api/types';

export type Row =
  | { kind: 'header'; key: string; day: string }
  /** `height` and `widths` are set by the justified layout; the square grid leaves them out. */
  | { kind: 'photos'; key: string; start: number; count: number; height?: number; widths?: number[] };

export const UNDATED = 'undated';

export function dayOf(item: AssetSummary): string {
  return item.taken_at ? item.taken_at.slice(0, 10) : UNDATED;
}

/** Lay photos out in rows of `columns`, with a header whenever the day changes (when `grouped`). */
export function buildRows(items: AssetSummary[], columns: number, grouped: boolean): Row[] {
  const rows: Row[] = [];
  const cols = Math.max(1, columns);
  let i = 0;
  while (i < items.length) {
    if (grouped) {
      const day = dayOf(items[i]!);
      let end = i + 1;
      while (end < items.length && dayOf(items[end]!) === day) end++;
      rows.push({ kind: 'header', key: `h${day}@${i}`, day });
      for (let s = i; s < end; s += cols) {
        rows.push({ kind: 'photos', key: `r${s}`, start: s, count: Math.min(cols, end - s) });
      }
      i = end;
    } else {
      rows.push({ kind: 'photos', key: `r${i}`, start: i, count: Math.min(cols, items.length - i) });
      i += cols;
    }
  }
  return rows;
}

export function rowIndexOf(rows: Row[], index: number): number {
  return rows.findIndex((r) => r.kind === 'photos' && index >= r.start && index < r.start + r.count);
}

/** Move up or down one row, keeping the column where possible. Returns the new photo index. */
export function moveVertical(rows: Row[], index: number, direction: 1 | -1, gap = 0): number {
  const at = rowIndexOf(rows, index);
  if (at < 0) return index;
  const here = rows[at] as Extract<Row, { kind: 'photos' }>;
  const column = index - here.start;
  for (let r = at + direction; r >= 0 && r < rows.length; r += direction) {
    const row = rows[r]!;
    if (row.kind !== 'photos') continue;
    // Rows of different widths: go to the photo whose middle is nearest to this one's.
    if (here.widths && row.widths) {
      const x = centreOf(here.widths, column, gap);
      let best = 0;
      let bestDistance = Infinity;
      for (let k = 0; k < row.count; k++) {
        const d = Math.abs(centreOf(row.widths, k, gap) - x);
        if (d < bestDistance) {
          best = k;
          bestDistance = d;
        }
      }
      return row.start + best;
    }
    return row.start + Math.min(column, row.count - 1);
  }
  return index;
}

/** Distance from the row's start to the middle of its k-th photo. */
export function centreOf(widths: number[], k: number, gap: number): number {
  let x = 0;
  for (let i = 0; i < k; i++) x += (widths[i] ?? 0) + gap;
  return x + (widths[k] ?? 0) / 2;
}

export function columnsFor(width: number, cell: number, gap: number): number {
  return Math.max(1, Math.floor((width + gap) / (cell + gap)));
}
