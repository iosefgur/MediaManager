import type { AssetSummary } from '../api/types';
import { dayOf, type Row } from './gridRows';

/** A photo wider or taller than this ratio gets a tile of this shape and is shown whole inside it (bands around it), so one panorama cannot make a row of slivers. */
export const MIN_ASPECT = 0.5;
export const MAX_ASPECT = 3;
const DEFAULT_ASPECT = 1.5;

export function aspectOf(item: Pick<AssetSummary, 'width' | 'height'>): number {
  if (!item.width || !item.height || item.width <= 0 || item.height <= 0) return DEFAULT_ASPECT;
  return Math.max(MIN_ASPECT, Math.min(MAX_ASPECT, item.width / item.height));
}

/**
 * Widths for photos with these aspect ratios so that, with `gap` between them, they fill `width`
 * exactly and all have the same height. Returns the height too. Widths are whole pixels.
 */
export function fillRow(aspects: number[], width: number, gap: number): { height: number; widths: number[] } {
  const room = Math.max(1, width - gap * (aspects.length - 1));
  const sum = aspects.reduce((a, b) => a + b, 0);
  const widths = aspects.map((a) => Math.max(1, Math.floor((a * room) / sum)));
  let left = room - widths.reduce((a, b) => a + b, 0);
  for (let i = 0; left > 0 && widths.length > 0; i = (i + 1) % widths.length, left--) widths[i]! += 1;
  return { height: Math.max(1, Math.round(room / sum)), widths };
}

/** A row that is not full keeps the target height, from the start edge. */
function looseRow(aspects: number[], target: number): { height: number; widths: number[] } {
  return { height: target, widths: aspects.map((a) => Math.max(1, Math.round(a * target))) };
}

/**
 * Lay photos out in rows that run from edge to edge, each photo keeping its shape. Rows close
 * to `target` high. The last row of each day (or of the list) is left loose unless it is nearly
 * full. Earlier rows never change when more photos are added after them, so loading the next
 * page does not make the picture jump.
 */
export function buildJustifiedRows(items: AssetSummary[], width: number, target: number, gap: number, grouped: boolean): Row[] {
  const rows: Row[] = [];
  const w = Math.max(50, width);
  let i = 0;
  while (i < items.length) {
    let end = items.length;
    if (grouped) {
      const day = dayOf(items[i]!);
      end = i + 1;
      while (end < items.length && dayOf(items[end]!) === day) end++;
      rows.push({ kind: 'header', key: `h${day}@${i}`, day });
    }
    let start = i;
    while (start < end) {
      const aspects: number[] = [];
      let count = 0;
      let done = false;
      while (start + count < end && !done) {
        aspects.push(aspectOf(items[start + count]!));
        count++;
        const natural = aspects.reduce((a, b) => a + b, 0) * target + gap * (count - 1);
        if (natural >= w) {
          done = true;
          if (count > 1) {
            // Is the row closer to the target without the photo just added?
            const room = (n: number) => w - gap * (n - 1);
            const sumWith = aspects.reduce((a, b) => a + b, 0);
            const sumWithout = sumWith - aspects[count - 1]!;
            const heightWith = room(count) / sumWith;
            const heightWithout = room(count - 1) / sumWithout;
            if (Math.abs(heightWithout - target) < Math.abs(heightWith - target)) {
              aspects.pop();
              count--;
            }
          }
        }
      }
      let layout: { height: number; widths: number[] };
      if (done) layout = fillRow(aspects, w, gap);
      else {
        const natural = aspects.reduce((a, b) => a + b, 0) * target + gap * (count - 1);
        // Nearly full: stretch a little rather than leave a small gap at the end.
        const stretched = fillRow(aspects, w, gap);
        layout = natural >= 0.8 * w && stretched.height <= target * 1.25 ? stretched : looseRow(aspects, target);
      }
      rows.push({ kind: 'photos', key: `r${start}`, start, count, height: layout.height, widths: layout.widths });
      start += count;
    }
    i = end;
  }
  return rows;
}

/** The height a row takes in the list, with the space under it. */
export function rowSpan(row: Row, cell: number, gap: number, header: number): number {
  if (row.kind === 'header') return header;
  return (row.height ?? cell) + gap;
}

/** The scrollTop that keeps the row of photo `index` at `offset` pixels below the top edge. */
export function anchoredTop(rows: Row[], index: number, offset: number, cell: number, gap: number, header: number): number {
  let top = 0;
  for (const row of rows) {
    if (row.kind === 'photos' && index >= row.start && index < row.start + row.count) return Math.max(0, top - offset);
    top += rowSpan(row, cell, gap, header);
  }
  return 0;
}
